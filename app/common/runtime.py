"""Compose the TinyMart application from tinySOA building blocks.

This is the file a developer reads to learn the wiring order:

1. build the bus from ``Config.custom.eventbus`` via ``create_event_bus``;
2. create the container, control-plane dispatcher and lifecycle manager;
3. bind service instances in a ``LocalServiceRegistry`` and build proxies;
4. register EventBus publisher/subscriber facades;
5. start declarative services with ``start_services`` and stop them in reverse.
"""

from __future__ import annotations

import asyncio
import logging
from typing import (
    Any,
    Awaitable,
    Dict,
    List,
    Mapping,
    Optional,
    Sequence,
    Tuple,
    Type,
)

from app.client import OrderClient
from app.common.broker import BrokerHandle, maybe_start_broker
from app.common.constants import (
    ORDER_CONFIRMED_TOPIC,
    ORDER_REJECTED_TOPIC,
    ORDER_TOPICS,
    SERVICE_NAMES,
)
from app.common.errors import TransientPaymentError
from app.common.interceptors import InterceptorBundle, build_interceptors
from app.common.settings import (
    catalog_from_config,
    event_bus_config_from,
    payment_settings_from_config,
)
from app.services import (
    InventoryService,
    NotificationService,
    OrderService,
    PaymentService,
)
from tinysoa import start_services
from tinysoa.config import Config, EventBusKind, create_event_bus
from tinysoa.core.errors import StateError, ValidationError
from tinysoa.eventbus import ManagedEventBus, TopicPublisher
from tinysoa.obs.metrics import MetricsCollector
from tinysoa.runtime import (
    Container,
    HealthCheckResult,
    HealthMonitor,
    InternalEventDispatcher,
    LifecycleManager,
    LocalServiceRegistry,
    ServiceProxy,
    ServiceProxyConfig,
)

logger = logging.getLogger(__name__)

#: TCPEventBus.open() has no connect timeout in the framework; a closed broker
#: port can otherwise hang the CLI indefinitely on WSL2.  InMemory is a no-op
#: and SOME/IP start owns its own SD timing, so only TCP is wrapped.
_TCP_CONNECT_TIMEOUT_S = 2.0

_START_ORDER: Tuple[Tuple[Type[Any], str], ...] = (
    (InventoryService, "inventory"),
    (PaymentService, "payment"),
    (NotificationService, "notifications"),
    (OrderService, "orders"),
)


class AppRuntime:
    """Owns the framework objects for one TinyMart run."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.container = Container()
        self.bus_config = event_bus_config_from(config)
        self.bus: ManagedEventBus = create_event_bus(self.bus_config)

        self.inventory: Optional[InventoryService] = None
        self.payment: Optional[PaymentService] = None
        self.notifications: Optional[NotificationService] = None
        self.orders: Optional[OrderService] = None

        self._publishers: Dict[str, TopicPublisher] = {}
        self._participants: List[Any] = []
        self._order_client: Optional[OrderClient] = None
        self._broker: Optional[BrokerHandle] = None
        self._started = False
        self._stopped = False
        self._stopping = False
        self._init_run_state()

    def _init_run_state(self) -> None:
        """Create the per-run observability/control-plane objects."""
        self.registry = LocalServiceRegistry()
        self.dispatcher = InternalEventDispatcher()
        self.lifecycle = LifecycleManager(
            self.container,
            strict_dependencies=True,
            internal_events=self.dispatcher,
        )
        self.metrics_collector = MetricsCollector()
        self.bundle: InterceptorBundle = build_interceptors(
            self.config, self.metrics_collector
        )
        self.health_monitor = HealthMonitor(
            self.container,
            self.dispatcher,
            interval_s=self.config.runtime.health_check_interval,
        )
        self.health: Dict[int, HealthCheckResult] = {}
        self._outer_timeout_ms: Optional[int] = None

    # ------------------------------------------------------------------ lifecycle

    @property
    def bus_kind(self) -> str:
        return self.bus_config.kind.value

    @property
    def order_client(self) -> OrderClient:
        if self._order_client is None:
            raise ValidationError("AppRuntime is not started")
        return self._order_client

    async def wait_for_notifications(self, expected: int, timeout: float = 1.0) -> int:
        """Wait until the notification subscriber has seen ``expected`` events.

        InMemory delivery is immediate; a broker topology delivers through a
        reader task, so the CLI waits briefly before building its summary.
        """
        if self.notifications is None:
            return 0
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while (
            len(self.notifications.notifications) < expected and loop.time() < deadline
        ):
            await asyncio.sleep(0.02)
        return len(self.notifications.notifications)

    async def start(self) -> None:
        """Start the bus, wire messaging, then start services in order."""
        if self._started:
            return
        # A stopped runtime may be restarted: descriptors are STOPPED, not
        # TERMINATED, and a fresh bus/publisher/service instance set is built.
        # Rebuild per-run observability so summaries do not leak the old run.
        if self._stopped:
            self._init_run_state()
        self._stopped = False
        try:
            self._broker = maybe_start_broker(self.config, self.bus_config)
            await self._start_bus()
            self._build_services()
            await self._register_messaging()
            await self._start_services()
            if self.config.runtime.enable_health_check:
                self.health = await self.health_monitor.check_once()
            self._order_client = OrderClient(
                self.registry,
                self._proxy_config(
                    max_attempts=1,
                    retry_on=(),
                    timeout_ms=self._outer_timeout_ms,
                ),
            )
            self._started = True
            logger.info(
                "TinyMart runtime started (bus=%s, services=%d)",
                self.bus_kind,
                len(self.container.list_services()),
            )
        except BaseException:
            await self.stop()
            raise

    async def stop(self) -> None:
        """Stop services in reverse dependency order and release the bus."""
        if self._stopped or self._stopping:
            return
        self._stopping = True
        cancelled: Optional[BaseException] = None
        try:
            for service_cls, attribute in reversed(_START_ORDER):
                instance = getattr(self, attribute)
                if instance is None:
                    continue
                cancelled = await self._teardown(
                    f"stop {service_cls.__name__}",
                    service_cls.stop(lifecycle=self.lifecycle),
                    cancelled,
                )

            for participant in self._participants:
                cancelled = await self._teardown(
                    "unregister subscriber",
                    self.bus.unregister(participant),
                    cancelled,
                )
            self._participants.clear()

            for publisher in self._publishers.values():
                cancelled = await self._teardown(
                    "unregister publisher",
                    self.bus.unregister(publisher),
                    cancelled,
                )
            self._publishers.clear()

            cancelled = await self._teardown(
                "stop event bus", self.bus.stop(), cancelled
            )
            if self._broker is not None:
                broker, self._broker = self._broker, None
                cancelled = await self._teardown(
                    "stop broker", broker.stop(), cancelled
                )
            cancelled = await self._teardown(
                "stop health monitor", self.health_monitor.stop(), cancelled
            )
        finally:
            self._started = False
            self._order_client = None
            # A truncated (cancelled) teardown may leave resources running;
            # keep the runtime stoppable so the caller can retry cleanup.
            self._stopped = cancelled is None
            self._stopping = False
        if cancelled is not None:
            raise cancelled
        logger.info("TinyMart runtime stopped")

    async def _teardown(
        self,
        label: str,
        awaitable: Awaitable[None],
        cancelled: Optional[BaseException],
    ) -> Optional[BaseException]:
        """Run one teardown step, recording cancellation for a final re-raise."""
        try:
            await awaitable
        except asyncio.CancelledError as exc:
            logger.warning("teardown cancelled: %s", label)
            return cancelled or exc
        except Exception:
            logger.exception("teardown step failed: %s", label)
        return cancelled

    # ------------------------------------------------------------------ wiring

    async def _start_bus(self) -> None:
        if self.bus_config.kind is not EventBusKind.TCP:
            await self.bus.start()
            return
        try:
            await asyncio.wait_for(self.bus.start(), timeout=_TCP_CONNECT_TIMEOUT_S)
        except asyncio.TimeoutError as exc:
            raise StateError(
                f"TCP bus did not connect within {_TCP_CONNECT_TIMEOUT_S:.0f}s; "
                "start a TCPEventBusBroker or use --bus inmemory"
            ) from exc

    def _build_services(self) -> None:
        catalog = catalog_from_config(self.config)
        payment_settings = payment_settings_from_config(self.config)

        self.inventory = InventoryService(catalog)
        self.payment = PaymentService(payment_settings)
        self.notifications = NotificationService()

        self.registry.bind(InventoryService.service_descriptor(), self.inventory)
        self.registry.bind(PaymentService.service_descriptor(), self.payment)
        self.registry.bind(NotificationService.service_descriptor(), self.notifications)

        attempts = max(1, self.config.client.retries + 1)
        payment_timeout_ms = payment_settings.timeout_ms
        if payment_timeout_ms is None:
            # Give the inner call (and its compensation) room inside the outer
            # order budget; otherwise both timeouts fire together and the outer
            # cancellation can race the inventory release.
            payment_timeout_ms = max(1, self.config.client.timeout_ms // (attempts + 2))
        self._outer_timeout_ms = max(
            self.config.client.timeout_ms,
            payment_timeout_ms * attempts + 100,
        )

        inventory_proxy = ServiceProxy.for_local(
            InventoryService.service_descriptor(),
            self.registry,
            self._proxy_config(max_attempts=1, retry_on=()),
        )
        payment_proxy = ServiceProxy.for_local(
            PaymentService.service_descriptor(),
            self.registry,
            self._proxy_config(
                max_attempts=attempts,
                # A charge is not idempotent: retry only the explicit transient
                # error, not timeouts that may already have reached the gateway.
                retry_on=(TransientPaymentError,),
                timeout_ms=payment_timeout_ms,
            ),
        )
        self.orders = OrderService(inventory_proxy, payment_proxy, self.emit)
        self.registry.bind(OrderService.service_descriptor(), self.orders)

    async def _register_messaging(self) -> None:
        for topic in ORDER_TOPICS:
            publisher = self.bus.publisher(topic)
            await self.bus.register(publisher)
            self._publishers[topic] = publisher

        notifier = self.notifications
        if notifier is None:
            raise ValidationError("NotificationService was not built")
        subscriptions = (
            (ORDER_CONFIRMED_TOPIC, notifier.on_order_confirmed),
            (ORDER_REJECTED_TOPIC, notifier.on_order_rejected),
        )
        for topic, handler in subscriptions:
            subscriber = self.bus.subscriber(topic, handler)
            await self.bus.register(subscriber)
            self._participants.append(subscriber)

    async def _start_services(self) -> None:
        classes: List[Type[Any]] = []
        instances: Dict[int, Any] = {}
        for service_cls, attribute in _START_ORDER:
            instance = getattr(self, attribute)
            if instance is None:
                raise ValidationError(f"{attribute} service was not built")
            classes.append(service_cls)
            instances[service_cls.service_descriptor().id] = instance
        await start_services(
            classes,
            self.container,
            instances=instances,
            lifecycle=self.lifecycle,
        )

    def _proxy_config(
        self,
        *,
        max_attempts: int,
        retry_on: Tuple[Type[BaseException], ...],
        timeout_ms: Optional[int] = None,
    ) -> ServiceProxyConfig:
        effective_timeout_ms = (
            self.config.client.timeout_ms if timeout_ms is None else timeout_ms
        )
        return ServiceProxyConfig(
            timeout=effective_timeout_ms / 1000.0,
            max_attempts=max_attempts,
            retry_backoff=lambda _attempt: 0.0,
            retry_on=retry_on,
            # Keep the breaker above the retry budget: the breaker sits inside
            # the retry loop, so a burst must not trip it mid-call.
            failure_threshold=max(10, max_attempts + 1),
            recovery_timeout=2.0,
            half_open_max_calls=1,
            interceptors=self.bundle.interceptors,
        )

    # ------------------------------------------------------------------ data plane

    async def emit(self, topic: str, payload: Mapping[str, Any]) -> None:
        """Publish a business event through a registered TopicPublisher."""
        publisher = self._publishers.get(topic)
        if publisher is None:
            raise ValidationError(f"no publisher registered for topic {topic!r}")
        await publisher.publish(dict(payload))

    def summary(self, orders: Sequence[Mapping[str, Any]]) -> Dict[str, Any]:
        """Build a JSON-ready snapshot of the run."""
        inventory = self.inventory.snapshot() if self.inventory else {}
        payment = (
            self.payment.snapshot() if self.payment else {"attempts": 0, "charges": 0}
        )
        notifications = (
            list(self.notifications.notifications) if self.notifications else []
        )

        metrics = [
            {
                "name": metric.name,
                "type": metric.type.value,
                "labels": dict(metric.labels),
                "value": metric.value,
            }
            for metric in self.metrics_collector.collect_all()
        ]

        tracing = self.bundle.tracing
        trace_count = len(tracing.traces) if tracing else 0
        span_count = (
            sum(len(context.get_all_spans()) for context in tracing.traces.values())
            if tracing
            else 0
        )

        statuses = [str(order.get("status")) for order in orders]
        confirmed = statuses.count("confirmed")
        health = {
            SERVICE_NAMES.get(service_id, str(service_id)): result.status.value
            for service_id, result in self.health.items()
        }
        control_plane = [
            f"{event.event_type.value}:"
            f"{SERVICE_NAMES.get(event.source_service_id, event.source_service_id)}"
            for event in self.dispatcher.history(limit=200)
        ]

        return {
            "bus": self.bus_kind,
            "orders": [dict(order) for order in orders],
            "confirmed": confirmed,
            "rejected": len(orders) - confirmed,
            "inventory": inventory,
            "notifications": notifications,
            "payment": payment,
            "metrics": metrics,
            "tracing": {"traces": trace_count, "spans": span_count},
            "audit": list(self.bundle.audit.entries) if self.bundle.audit else [],
            "health": health,
            "control_plane": control_plane,
        }

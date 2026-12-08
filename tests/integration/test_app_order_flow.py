"""End-to-end tests for the ``app/`` TinyMart application case.

The app's ``@Service`` classes are decorated at import time, and the declarative
metadata owns a class-global ``asyncio.Lock``.  All async tests in this module
therefore share one module-scoped event loop
(``pytest.mark.asyncio(loop_scope="module")``); do not run this file under
``pytest-xdist`` with process isolation disabled.  Every test injects fresh
service instances and stops the runtime in ``finally``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Mapping, Optional

import pytest

from app.common.constants import (
    ORDER_REJECTED_TOPIC,
    SERVICE_ID_INVENTORY,
    SERVICE_ID_NOTIFICATION,
    SERVICE_ID_ORDER,
    SERVICE_ID_PAYMENT,
)
from app.common.runtime import AppRuntime
from app.common.settings import event_bus_config_from
from app.main import main as cli_main
from app.services import (
    InventoryService,
    NotificationService,
    OrderService,
    PaymentService,
)
from tinysoa import service as declare_service
from tinysoa.config import Config, ConfigLoader, EventBusKind, create_event_bus
from tinysoa.core.errors import DependencyError, ValidationError
from tinysoa.core.model import ServiceDependency, ServiceStatus
from tinysoa.eventbus import InMemoryEventBus, TCPEventBus
from tinysoa.runtime import (
    Container,
    InternalEventDispatcher,
    InternalEventType,
    LifecycleManager,
)

APP_CONFIG = Path(__file__).resolve().parents[2] / "app" / "config" / "app.json"
pytestmark = pytest.mark.integration
MODULE_LOOP = pytest.mark.asyncio(loop_scope="module")


def load_config(
    overrides: Optional[Mapping[str, Any]] = None,
    *,
    env_prefix: str = "TINYSOA_APP_TEST_",
) -> Config:
    """Load the shipped app config with optional deep overrides."""
    return ConfigLoader().load(
        file_path=APP_CONFIG,
        env_prefix=env_prefix,
        override=dict(overrides or {}),
    )


@asynccontextmanager
async def running_runtime(config: Config) -> AsyncIterator[AppRuntime]:
    runtime = AppRuntime(config)
    try:
        await runtime.start()
        yield runtime
    finally:
        await runtime.stop()


def metric_value(summary: Mapping[str, Any], name: str, **labels: str) -> float:
    for metric in summary["metrics"]:
        if metric["name"] == name and all(
            metric["labels"].get(key) == value for key, value in labels.items()
        ):
            return metric["value"]
    raise AssertionError(f"metric {name!r} with labels {labels!r} not found")


# ---------------------------------------------------------------------------
# Happy path and business rejections
# ---------------------------------------------------------------------------


@MODULE_LOOP
async def test_confirmed_order_flow_updates_all_views() -> None:
    async with running_runtime(load_config()) as runtime:
        first = await runtime.order_client.place_order("order-001", "SKU-COFFEE", 2)
        second = await runtime.order_client.place_order("order-002", "SKU-TEA", 1)

        summary = runtime.summary([first, second])

        assert first["status"] == "confirmed"
        assert first["total_cents"] == 2598
        assert first["transaction_id"] == "tx-order-001"
        assert second["status"] == "confirmed"
        assert summary["confirmed"] == 2
        assert summary["rejected"] == 0
        assert summary["inventory"] == {"SKU-COFFEE": 3, "SKU-TEA": 1}
        assert summary["payment"] == {"attempts": 2, "charges": 2}
        assert len(summary["notifications"]) == 2
        assert {entry["topic"] for entry in summary["notifications"]} == {
            "order.confirmed"
        }
        assert summary["metrics"]
        assert summary["tracing"]["traces"] >= 1
        assert summary["tracing"]["spans"] >= 1
        assert summary["audit"]
        assert set(summary["health"].values()) == {"healthy"}
        assert summary["control_plane"]
        # The CLI's --json path relies on the summary being JSON-serializable.
        assert json.loads(json.dumps(summary))["confirmed"] == 2

        running = runtime.container.get_running_services()
        assert len(running) == 4


@MODULE_LOOP
async def test_transient_payment_failures_are_retried() -> None:
    config = load_config(
        {
            "client": {"retries": 2},
            "custom": {"payment": {"fail_first_attempts": 2}},
        }
    )
    async with running_runtime(config) as runtime:
        result = await runtime.order_client.place_order("order-001", "SKU-COFFEE", 1)
        summary = runtime.summary([result])

        assert result["status"] == "confirmed"
        assert result["payment_attempt"] == 3
        assert runtime.payment is not None
        assert runtime.payment.attempts == 3
        assert len(runtime.payment.charges) == 1
        assert runtime.inventory is not None
        assert runtime.inventory.snapshot()["SKU-COFFEE"] == 4
        assert summary["payment"] == {"attempts": 3, "charges": 1}
        assert (
            metric_value(
                summary, "rpc_calls_total", service="PaymentService", method="charge"
            )
            == 3
        )
        assert (
            metric_value(
                summary, "rpc_errors_total", service="PaymentService", method="charge"
            )
            == 2
        )


@MODULE_LOOP
async def test_out_of_stock_is_a_result_not_an_exception() -> None:
    config = load_config(
        {"custom": {"catalog": {"SKU-TEA": {"price_cents": 899, "stock": 1}}}}
    )
    async with running_runtime(config) as runtime:
        result = await runtime.order_client.place_order("order-001", "SKU-TEA", 2)

        assert result["status"] == "rejected"
        assert result["reason"] == "out_of_stock"
        assert runtime.payment is not None
        assert runtime.payment.attempts == 0
        assert runtime.inventory is not None
        assert runtime.inventory.snapshot()["SKU-TEA"] == 1
        assert runtime.notifications is not None
        assert len(runtime.notifications.notifications) == 1
        assert runtime.notifications.notifications[0]["topic"] == ORDER_REJECTED_TOPIC


@MODULE_LOOP
async def test_duplicate_order_id_does_not_decrement_stock_twice() -> None:
    async with running_runtime(load_config()) as runtime:
        first = await runtime.order_client.place_order("order-001", "SKU-COFFEE", 1)
        second = await runtime.order_client.place_order("order-001", "SKU-COFFEE", 1)

        assert first["status"] == "confirmed"
        assert second["status"] == "rejected"
        assert second["reason"] == "duplicate_order"
        assert runtime.inventory is not None
        assert runtime.inventory.snapshot()["SKU-COFFEE"] == 4
        assert runtime.payment is not None
        assert len(runtime.payment.charges) == 1
        assert runtime.notifications is not None
        assert len(runtime.notifications.notifications) == 2


@MODULE_LOOP
async def test_payment_rejection_compensates_inventory() -> None:
    config = load_config(
        {"custom": {"catalog": {"SKU-FREE": {"price_cents": 0, "stock": 1}}}}
    )
    async with running_runtime(config) as runtime:
        result = await runtime.order_client.place_order("order-001", "SKU-FREE", 1)

        assert result["status"] == "rejected"
        assert result["reason"] == "invalid_amount"
        assert result["compensation"]["released"] is True
        assert runtime.inventory is not None
        assert runtime.inventory.snapshot()["SKU-FREE"] == 1
        assert runtime.payment is not None
        assert runtime.payment.attempts == 1
        assert runtime.payment.charges == []


@MODULE_LOOP
async def test_payment_exhaustion_compensates_inventory() -> None:
    config = load_config(
        {
            "client": {"retries": 1},
            "custom": {
                "catalog": {"SKU-COFFEE": {"price_cents": 1299, "stock": 2}},
                "payment": {"fail_first_attempts": 99},
            },
        }
    )
    async with running_runtime(config) as runtime:
        result = await runtime.order_client.place_order("order-001", "SKU-COFFEE", 1)
        summary = runtime.summary([result])

        assert result["status"] == "rejected"
        assert result["reason"] == "payment_transient"
        assert result["compensation"]["released"] is True
        assert runtime.payment is not None
        assert runtime.payment.attempts == 2
        assert runtime.inventory is not None
        assert runtime.inventory.snapshot()["SKU-COFFEE"] == 2
        assert summary["payment"] == {"attempts": 2, "charges": 0}
        assert (
            metric_value(
                summary, "rpc_errors_total", service="PaymentService", method="charge"
            )
            == 2
        )


@MODULE_LOOP
async def test_payment_timeout_rejects_and_restores_stock() -> None:
    # No explicit payment.timeout_ms: the runtime derives an inner timeout
    # smaller than the outer order budget, so the inner timeout fires first.
    config = load_config(
        {
            "client": {"timeout_ms": 50, "retries": 0},
            "custom": {"payment": {"latency_ms": 200}},
        }
    )
    started = time.monotonic()
    async with running_runtime(config) as runtime:
        result = await runtime.order_client.place_order("order-001", "SKU-COFFEE", 1)
        elapsed = time.monotonic() - started

        assert result["status"] == "rejected"
        assert result["reason"] == "timeout"
        assert result["compensation"]["released"] is True
        assert runtime.payment is not None
        assert runtime.payment.attempts == 1
        assert runtime.inventory is not None
        assert runtime.inventory.snapshot()["SKU-COFFEE"] == 5

    assert elapsed < 2.0


@MODULE_LOOP
async def test_outer_cancellation_still_releases_inventory() -> None:
    config = load_config(
        {
            "client": {"timeout_ms": 500, "retries": 0},
            "custom": {"payment": {"latency_ms": 200}},
        }
    )
    async with running_runtime(config) as runtime:
        assert runtime.orders is not None
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(
                runtime.orders.place_order("order-001", "SKU-COFFEE", 1),
                timeout=0.1,
            )

        # The cancellation path must still run the shielded compensation.
        assert runtime.inventory is not None
        assert runtime.inventory.snapshot()["SKU-COFFEE"] == 5
        assert runtime.payment is not None
        assert runtime.payment.attempts == 1


@MODULE_LOOP
async def test_infrastructure_failure_is_not_reported_as_business_rejection() -> None:
    async with running_runtime(load_config()) as runtime:
        assert runtime.payment is not None

        async def broken_charge(order_id: str, amount_cents: int) -> dict:
            raise ValueError("boom")

        runtime.payment.charge = broken_charge  # type: ignore[method-assign]
        assert runtime.inventory is not None

        with pytest.raises(Exception) as excinfo:
            await runtime.order_client.place_order("order-001", "SKU-COFFEE", 1)

        assert isinstance(excinfo.value.__cause__, ValueError)
        assert runtime.inventory.snapshot()["SKU-COFFEE"] == 5


# ---------------------------------------------------------------------------
# Lifecycle and control plane
# ---------------------------------------------------------------------------


@MODULE_LOOP
async def test_required_dependency_must_be_running() -> None:
    @declare_service(service_id=0x9001)
    class Dependency:
        pass

    @declare_service(service_id=0x9002, dependencies=[ServiceDependency(0x9001)])
    class Dependent:
        pass

    container = Container()
    manager = LifecycleManager(container, internal_events=InternalEventDispatcher())
    Dependency.register(container)

    with pytest.raises(DependencyError):
        await Dependent.start(instance=Dependent(), lifecycle=manager)

    assert container.get_service(0x9002) is None
    assert Dependent.service_descriptor().status is ServiceStatus.INIT

    await Dependency.start(instance=Dependency(), lifecycle=manager)
    await Dependent.start(instance=Dependent(), lifecycle=manager)
    assert Dependent.service_descriptor().status is ServiceStatus.RUNNING

    await Dependent.stop(lifecycle=manager)
    await Dependency.stop(lifecycle=manager)


@MODULE_LOOP
async def test_control_plane_publishes_start_and_stop_order() -> None:
    runtime = AppRuntime(load_config())
    await runtime.start()
    try:
        ready = runtime.dispatcher.history(InternalEventType.SERVICE_READY)
    finally:
        await runtime.stop()

    assert [event.source_service_id for event in ready] == [
        SERVICE_ID_INVENTORY,
        SERVICE_ID_PAYMENT,
        SERVICE_ID_NOTIFICATION,
        SERVICE_ID_ORDER,
    ]

    stopped = runtime.dispatcher.history(InternalEventType.SERVICE_STOPPED)
    assert [event.source_service_id for event in stopped] == [
        SERVICE_ID_ORDER,
        SERVICE_ID_NOTIFICATION,
        SERVICE_ID_PAYMENT,
        SERVICE_ID_INVENTORY,
    ]

    for service_cls in (
        InventoryService,
        PaymentService,
        NotificationService,
        OrderService,
    ):
        assert service_cls.service_descriptor().status is ServiceStatus.STOPPED


@MODULE_LOOP
async def test_runtime_can_restart_after_stop() -> None:
    runtime = AppRuntime(load_config())
    await runtime.start()
    first = await runtime.order_client.place_order("order-000", "SKU-COFFEE", 1)
    assert first["status"] == "confirmed"
    await runtime.stop()
    with pytest.raises(ValidationError):
        _ = runtime.order_client

    await runtime.start()
    try:
        # Per-run observability is rebuilt: only the new READY/dependency facts.
        assert len(runtime.dispatcher.history(limit=100)) == 6
        result = await runtime.order_client.place_order("order-001", "SKU-COFFEE", 1)
        summary = runtime.summary([result])
        assert result["status"] == "confirmed"
        assert summary["tracing"]["traces"] == 3
        assert len(summary["audit"]) == 6
    finally:
        await runtime.stop()

    for service_cls in (
        InventoryService,
        PaymentService,
        NotificationService,
        OrderService,
    ):
        assert service_cls.service_descriptor().status is ServiceStatus.STOPPED


@MODULE_LOOP
async def test_cancelled_stop_can_be_retried() -> None:
    runtime = AppRuntime(load_config())
    await runtime.start()

    started = asyncio.Event()
    original_bus_stop = runtime.bus.stop

    async def slow_bus_stop() -> None:
        started.set()
        await asyncio.Event().wait()

    runtime.bus.stop = slow_bus_stop  # type: ignore[method-assign]
    task = asyncio.create_task(runtime.stop())
    try:
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    finally:
        runtime.bus.stop = original_bus_stop  # type: ignore[method-assign]
        await runtime.stop()

    for service_cls in (
        InventoryService,
        PaymentService,
        NotificationService,
        OrderService,
    ):
        assert service_cls.service_descriptor().status is ServiceStatus.STOPPED


# ---------------------------------------------------------------------------
# Configuration surface
# ---------------------------------------------------------------------------


def test_file_env_and_override_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    # Dedicated prefix so ambient TINYSOA_* variables cannot perturb this test.
    prefix = "TINYSOA_APP_TEST_"
    monkeypatch.setenv(f"{prefix}CLIENT_TIMEOUT_MS", "1234")

    from_env = ConfigLoader().load(file_path=APP_CONFIG, env_prefix=prefix)
    assert from_env.client.timeout_ms == 1234

    overridden = ConfigLoader().load(
        file_path=APP_CONFIG,
        env_prefix=prefix,
        override={"client": {"timeout_ms": 99}},
    )
    assert overridden.client.timeout_ms == 99
    assert "SKU-COFFEE" in overridden.custom["catalog"]


def test_eventbus_kind_follows_nested_config_override() -> None:
    local = load_config()
    assert event_bus_config_from(local).kind is EventBusKind.INMEMORY
    assert isinstance(create_event_bus(event_bus_config_from(local)), InMemoryEventBus)

    remote = load_config({"custom": {"eventbus": {"kind": "tcp"}}})
    bus_config = event_bus_config_from(remote)
    assert bus_config.kind is EventBusKind.TCP
    # Construction opens no socket; only start() connects to a broker.
    assert isinstance(create_event_bus(bus_config), TCPEventBus)


@MODULE_LOOP
async def test_interceptor_selection_follows_config() -> None:
    config = load_config(
        {
            "observability": {"enable_tracing": False},
            "interceptors": [{"type": "audit"}, {"type": "metrics"}],
        }
    )
    async with running_runtime(config) as runtime:
        result = await runtime.order_client.place_order("order-001", "SKU-COFFEE", 1)
        summary = runtime.summary([result])

        assert result["status"] == "confirmed"
        assert summary["tracing"] == {"traces": 0, "spans": 0}
        assert summary["audit"]
        assert summary["metrics"]


def test_cli_dry_run_prints_json_plan(capsys: pytest.CaptureFixture[str]) -> None:
    root = logging.getLogger()
    previous_level = root.level
    try:
        exit_code = cli_main(
            [
                "--dry-run",
                "--json",
                "--orders",
                "2",
                "--sku",
                "SKU-TEA",
                "--quantity",
                "3",
                "--log-level",
                "ERROR",
            ]
        )
    finally:
        root.setLevel(previous_level)

    assert exit_code == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["dry_run"] is True
    assert plan["orders"] == ["order-001", "order-002"]
    assert plan["sku"] == "SKU-TEA"
    assert plan["quantity"] == 3
    assert plan["bus"] == "inmemory"
    assert plan["interceptors"]


def test_cli_dry_run_rejects_unconstructible_bus(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()
    previous_level = root.level
    try:
        exit_code = cli_main(
            ["--dry-run", "--json", "--bus", "someip", "--log-level", "ERROR"]
        )
    finally:
        root.setLevel(previous_level)

    assert exit_code == 2
    assert "SOME/IP" in capsys.readouterr().err


def test_cli_config_error_exits_2_without_dry_run(
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = logging.getLogger()
    previous_level = root.level
    try:
        exit_code = cli_main(["--bus", "someip", "--log-level", "ERROR"])
    finally:
        root.setLevel(previous_level)

    assert exit_code == 2
    assert "SOME/IP" in capsys.readouterr().err

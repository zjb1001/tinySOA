#!/usr/bin/env python3
"""TinyMart CLI: run the order flow and print a developer-facing summary.

Run from the repository root.  ``tinysoa`` lives under ``src/``, so the
PYTHONPATH prefix is required (``make -C app run`` sets it for you)::

    PYTHONPATH=.:src:third_party/pysomeip/src \
        .venv/bin/python -m app.main --orders 3
    PYTHONPATH=.:src:third_party/pysomeip/src \
        .venv/bin/python -m app.main --orders 1 --payment-failures 2 --json
    PYTHONPATH=.:src:third_party/pysomeip/src \
        .venv/bin/python -m app.main --orders 1 \
        --payment-latency-ms 100 --payment-timeout-ms 20
    PYTHONPATH=.:src:third_party/pysomeip/src \
        .venv/bin/python -m app.main --dry-run --json

Exit codes: 0 = scenario completed (business rejections included), 1 = runtime
failure, 2 = bad arguments or configuration.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence

from app.common.interceptors import build_interceptors
from app.common.runtime import AppRuntime
from app.common.settings import (
    catalog_from_config,
    event_bus_config_from,
    payment_settings_from_config,
)
from tinysoa.config import Config, ConfigLoader, create_event_bus
from tinysoa.core.errors import ValidationError
from tinysoa.obs.metrics import MetricsCollector

DEFAULT_CONFIG = Path(__file__).resolve().parent / "config" / "app.json"
LOG = logging.getLogger("app.main")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.main",
        description="TinyMart order flow on tinySOA",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="JSON/YAML config file (default: app/config/app.json)",
    )
    parser.add_argument("--orders", type=int, default=3, help="number of orders")
    parser.add_argument("--sku", default="SKU-COFFEE", help="SKU to order")
    parser.add_argument("--quantity", type=int, default=1, help="units per order")
    parser.add_argument(
        "--payment-failures",
        type=int,
        default=None,
        help="make the first N payment attempts fail transiently",
    )
    parser.add_argument(
        "--payment-latency-ms",
        type=int,
        default=None,
        help="inject payment latency (used to exercise the timeout policy)",
    )
    parser.add_argument(
        "--payment-timeout-ms",
        type=int,
        default=None,
        help=(
            "per-service payment timeout "
            "(default: derived from client.timeout_ms and retries)"
        ),
    )
    parser.add_argument(
        "--bus",
        type=str.lower,
        choices=("inmemory", "tcp", "someip"),
        default=None,
        help="override custom.eventbus.kind",
    )
    parser.add_argument(
        "--log-level",
        type=str.lower,
        choices=("debug", "info", "warning", "error"),
        default=None,
        help="override logging.level",
    )
    parser.add_argument(
        "--json", action="store_true", help="print a JSON summary on stdout"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="validate config and print the plan without starting services",
    )
    return parser


def _override_from_args(args: argparse.Namespace) -> Dict[str, Any]:
    override: Dict[str, Any] = {}
    custom: Dict[str, Any] = {}

    payment: Dict[str, Any] = {}
    if args.payment_failures is not None:
        payment["fail_first_attempts"] = args.payment_failures
    if args.payment_latency_ms is not None:
        payment["latency_ms"] = args.payment_latency_ms
    if args.payment_timeout_ms is not None:
        payment["timeout_ms"] = args.payment_timeout_ms
    if payment:
        custom["payment"] = payment
    if args.bus is not None:
        custom["eventbus"] = {"kind": args.bus}
    if custom:
        override["custom"] = custom

    logging_override: Dict[str, Any] = {}
    if args.log_level is not None:
        logging_override["level"] = args.log_level
    if args.json:
        logging_override["output"] = "stderr"
    if logging_override:
        override["logging"] = logging_override
    return override


def load_config(args: argparse.Namespace) -> Config:
    path = Path(args.config) if args.config else DEFAULT_CONFIG
    if args.config and not path.exists():
        raise ValidationError(f"config file not found: {path}")
    return ConfigLoader().load(
        file_path=path,
        env_prefix="TINYSOA_",
        override=_override_from_args(args),
    )


def configure_logging(config: Config, *, json_mode: bool) -> None:
    """Apply the logging section without stealing pytest's handlers."""
    level = getattr(logging, config.logging.level.value.upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(level)
    if root.handlers:
        return

    if config.logging.output == "file" and config.logging.file_path:
        handler: logging.Handler = logging.FileHandler(config.logging.file_path)
    else:
        stream = (
            sys.stderr if json_mode or config.logging.output == "stderr" else sys.stdout
        )
        handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter(config.logging.format))
    root.addHandler(handler)


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.orders < 1:
        parser.error("--orders must be >= 1")
    if args.quantity < 1:
        parser.error("--quantity must be >= 1")
    if args.payment_failures is not None and args.payment_failures < 0:
        parser.error("--payment-failures must be >= 0")
    if args.payment_latency_ms is not None and args.payment_latency_ms < 0:
        parser.error("--payment-latency-ms must be >= 0")
    if args.payment_timeout_ms is not None and args.payment_timeout_ms <= 0:
        parser.error("--payment-timeout-ms must be > 0")


def _require_sku(config: Config, sku: str) -> None:
    catalog = catalog_from_config(config)
    if sku not in catalog:
        known = ", ".join(sorted(catalog))
        raise ValidationError(f"unknown SKU {sku!r}; configured SKUs: {known}")


def _validate_constructible(config: Config) -> None:
    """Validate app-level settings that ``AppRuntime`` constructs lazily.

    Schema validation alone accepts SOME/IP without bindings or an unknown
    interceptor type; catching them in the config phase keeps exit code 2
    ("bad configuration") accurate for both dry-run and real runs.
    """
    create_event_bus(event_bus_config_from(config))
    payment_settings_from_config(config)
    build_interceptors(config, MetricsCollector())


def _dry_run_plan(
    config: Config, args: argparse.Namespace, path: Path
) -> Dict[str, Any]:
    catalog = catalog_from_config(config)
    item = catalog[args.sku]
    bus = event_bus_config_from(config)
    payment = payment_settings_from_config(config)
    return {
        "dry_run": True,
        "config": str(path),
        "bus": bus.kind.value,
        "orders": [f"order-{index + 1:03d}" for index in range(args.orders)],
        "sku": args.sku,
        "quantity": args.quantity,
        "unit_price_cents": item.price_cents,
        "stock": item.stock,
        "timeout_ms": config.client.timeout_ms,
        "retries": config.client.retries,
        "payment": {
            "fail_first_attempts": payment.fail_first_attempts,
            "latency_ms": payment.latency_ms,
            "timeout_ms": payment.timeout_ms,
        },
        "interceptors": [entry.type for entry in config.interceptors],
        "catalog": {
            name: {"price_cents": value.price_cents, "stock": value.stock}
            for name, value in catalog.items()
        },
    }


def _print_plan(plan: Mapping[str, Any]) -> None:
    print(f"config        : {plan['config']}")
    print(f"bus           : {plan['bus']}")
    print(f"orders        : {', '.join(plan['orders'])}")
    print(
        f"sku           : {plan['sku']} x{plan['quantity']} "
        f"(unit={plan['unit_price_cents']} cents, stock={plan['stock']})"
    )
    print(f"client        : timeout={plan['timeout_ms']}ms retries={plan['retries']}")
    print(f"payment       : {plan['payment']}")
    print(f"interceptors  : {', '.join(plan['interceptors']) or '(none)'}")
    print("dry-run: config validated; no services started")


async def run_scenario(
    config: Config,
    *,
    order_count: int,
    sku: str,
    quantity: int,
) -> Dict[str, Any]:
    """Start the runtime, place ``order_count`` orders, and collect a summary."""
    runtime = AppRuntime(config)
    try:
        await runtime.start()
        client = runtime.order_client
        results: List[Dict[str, Any]] = []
        for index in range(order_count):
            order_id = f"order-{index + 1:03d}"
            results.append(await client.place_order(order_id, sku, quantity))
        await runtime.wait_for_notifications(len(results), timeout=1.0)
        return runtime.summary(results)
    finally:
        await runtime.stop()


def _print_human(summary: Mapping[str, Any]) -> None:
    print(f"=== TinyMart on tinySOA (bus={summary['bus']}) ===")
    for order in summary["orders"]:
        if order["status"] == "confirmed":
            print(
                f"[{order['order_id']}] confirmed  {order['sku']} "
                f"x{order['quantity']}  total={order['total_cents']}  "
                f"tx={order['transaction_id']}"
            )
        else:
            detail = order.get("error") or order.get("detail") or ""
            print(
                f"[{order['order_id']}] rejected   "
                f"reason={order['reason']}  {detail}"
            )
    print("--- summary ---")
    print(
        f"orders        : {summary['confirmed']} confirmed / "
        f"{summary['rejected']} rejected"
    )
    print(f"inventory     : {summary['inventory']}")
    print(f"notifications : {len(summary['notifications'])}")
    print(
        f"payment       : {summary['payment']['attempts']} attempt(s), "
        f"{summary['payment']['charges']} charge(s)"
    )
    print(f"metrics       : {len(summary['metrics'])} series")
    print(
        f"tracing       : {summary['tracing']['traces']} trace(s), "
        f"{summary['tracing']['spans']} span(s)"
    )
    print(f"health        : {summary['health']}")
    print(f"control-plane : {len(summary['control_plane'])} event(s)")
    if summary["audit"]:
        print(f"audit         : {len(summary['audit'])} line(s)")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _validate_args(parser, args)

    path = Path(args.config) if args.config else DEFAULT_CONFIG
    try:
        config = load_config(args)
        configure_logging(config, json_mode=args.json)
        _require_sku(config, args.sku)
        _validate_constructible(config)

        if args.dry_run:
            plan = _dry_run_plan(config, args, path)
            if args.json:
                print(json.dumps(plan, ensure_ascii=False, indent=2))
            else:
                _print_plan(plan)
            return 0
    except ValidationError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130

    try:
        summary = asyncio.run(
            run_scenario(
                config,
                order_count=args.orders,
                sku=args.sku,
                quantity=args.quantity,
            )
        )
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2, default=str))
        else:
            _print_human(summary)
        return 0
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        LOG.exception("TinyMart run failed")
        print(f"run failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

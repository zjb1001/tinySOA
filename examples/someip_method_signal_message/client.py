#!/usr/bin/env python3
"""SOME/IP signal ingest client — signal → message → method call.

Each raw ``SignalReading`` is wrapped into a ``SignalMessage`` envelope and
invoked as the ``ingest_signal`` SOME/IP method.  A final ``get_last_signal``
call verifies the server kept the decoded value.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from typing import Dict, List, Optional, Sequence

from .signal_contract import (
    CLIENT_PORT,
    LOCAL_IP,
    DeclarativeServiceClient,
    SignalIngestContract,
    SignalReading,
    encode_signal_message,
)

logger = logging.getLogger("signal.client")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def build_samples() -> List[tuple[SignalReading, str]]:
    return [
        (SignalReading("vehicle_speed", 42.5, "km/h"), "speed-sensor"),
        (SignalReading("battery_temp", 31.2, "degC"), "bms"),
        (SignalReading("door_state", 1.0, "state"), "bcm"),
    ]


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SOME/IP signal ingest client")
    parser.add_argument(
        "--host", default=LOCAL_IP, help=f"local bind address (default: {LOCAL_IP})"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=CLIENT_PORT,
        help=f"local unicast port (default: {CLIENT_PORT})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=5.0,
        help="per-call timeout in seconds (default: 5.0)",
    )
    parser.add_argument(
        "--log-level", default="INFO", choices=LOG_LEVELS, help="logging verbosity"
    )
    return parser.parse_args(argv)


async def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s.%(msecs)03d | %(name)s | %(levelname)s | %(message)s",
        datefmt="%H:%M:%S",
    )

    # The contract is the client/server association: same (SERVICE_ID,
    # INSTANCE_ID) and @rpc method ids.  There is no server URL here; the
    # proxy resolves the server address through SOME/IP SD at call time.
    client = DeclarativeServiceClient(
        SignalIngestContract,
        local_ip=args.host,
        local_port=args.port,
        timeout=args.timeout,
    )
    try:
        await client.start()
    except Exception as exc:
        logger.error("cannot start SOME/IP client: %s", exc)
        return 1
    logger.info(
        "client binding from %s: %s",
        SignalIngestContract.__name__,
        client.describe(),
    )

    passed = 0
    failed = 0
    expected: Dict[str, float] = {}
    samples = build_samples()

    try:
        for reading, source in samples:
            message = encode_signal_message(reading, source)
            payload = message.to_payload()
            logger.info(
                "SEND ingest_signal (0x%04x) service=0x%04x:%04x signal=%s source=%s payload=%s",
                client.binding.methods["ingest_signal"],
                client.binding.service_id,
                client.binding.instance_id,
                reading.name,
                source,
                json.dumps(payload, ensure_ascii=False),
            )
            expected[reading.name] = reading.value
            try:
                ack = await client.ingest_signal(payload)
                ok = (
                    ack.get("accepted") is True
                    and ack.get("message_id") == message.message_id
                    and ack.get("signal") == reading.name
                    and ack.get("value") == reading.value
                )
                if ok:
                    passed += 1
                else:
                    failed += 1
                logger.info(
                    "%s ingest_signal %s=%s %s message_id=%s",
                    "PASS" if ok else "FAIL",
                    reading.name,
                    reading.value,
                    reading.unit,
                    message.message_id,
                )
            except asyncio.TimeoutError:
                failed += 1
                logger.error("TIMEOUT ingest_signal %s", reading.name)
            except Exception as exc:
                failed += 1
                logger.error("ERROR ingest_signal %s — %s", reading.name, exc)

        for name, value in expected.items():
            try:
                result = await client.get_last_signal({"name": name})
                ok = result.get("signal") == name and result.get("value") == value
                if ok:
                    passed += 1
                else:
                    failed += 1
                logger.info(
                    "%s get_last_signal %s=%s %s",
                    "PASS" if ok else "FAIL",
                    name,
                    result.get("value"),
                    result.get("unit"),
                )
            except asyncio.TimeoutError:
                failed += 1
                logger.error("TIMEOUT get_last_signal %s", name)
            except Exception as exc:
                failed += 1
                logger.error("ERROR get_last_signal %s — %s", name, exc)
    finally:
        await client.stop()

    total = passed + failed
    logger.info("Results: %d passed, %d failed, %d total", passed, failed, total)
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(1)

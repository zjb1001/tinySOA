#!/usr/bin/env python3
"""Subscribe to the declarative ``status`` eventgroup.

``StatusSubscriber.start(bind=SomeIPBind(is_publisher=False))`` subscribes the
declared eventgroup and dispatches ``(event_id, payload)`` to
``on_status``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from typing import List, Optional, Sequence, Tuple

from tinysoa import Service, SomeIPBind

from .contract import (
    EVENTGROUP_ID,
    INSTANCE_ID,
    LOCAL_IP,
    MAJOR_VERSION,
    MINOR_VERSION,
    SERVICE_ID,
    SERVICE_NAME,
    STATUS_EVENT_ID,
    StatusContract,
    StatusReport,
)

logger = logging.getLogger("declarative_eventgroup.subscriber")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


@Service(
    service_id=SERVICE_ID,
    name=SERVICE_NAME,
    version=(MAJOR_VERSION, MINOR_VERSION),
    instance_id=INSTANCE_ID,
)
class StatusSubscriber(StatusContract):
    """Concrete subscriber implementation."""

    def __init__(self, want: int = 3) -> None:
        self.want = want
        self.received: List[Tuple[int, StatusReport]] = []
        self._done = asyncio.Event()

    async def get_status(self, payload: dict) -> dict:
        raise NotImplementedError("subscriber does not serve get_status")

    async def on_status(self, event_id: int, payload: bytes) -> None:
        report = StatusReport.from_bytes(payload)
        self.received.append((event_id, report))
        logger.info(
            "RECEIVED eventgroup=0x%04x event=0x%04x state=%s level=%d",
            EVENTGROUP_ID,
            event_id,
            report.state,
            report.level,
        )
        if len(self.received) >= self.want:
            self._done.set()

    async def wait(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self._done.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="declarative SOME/IP eventgroup subscriber"
    )
    parser.add_argument(
        "--host", default=LOCAL_IP, help=f"local bind address (default: {LOCAL_IP})"
    )
    parser.add_argument(
        "--want", type=int, default=3, help="events to receive (default: 3)"
    )
    parser.add_argument(
        "--timeout", type=float, default=40.0, help="max wait in seconds"
    )
    parser.add_argument(
        "--log-level", default="INFO", choices=LOG_LEVELS, help="logging verbosity"
    )
    return parser.parse_args(argv)


async def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s.%(msecs)03d | SUBSCRIBER | %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.want <= 0:
        logger.error("--want must be positive")
        return 2

    instance = StatusSubscriber(want=args.want)
    await StatusSubscriber.start(
        instance=instance,
        bind=SomeIPBind(local_ip=args.host, is_publisher=False),
    )
    logger.info(
        "subscriber bound — service_id=0x%04x instance=0x%04x eventgroup=0x%04x "
        "want=%d timeout=%.0fs",
        SERVICE_ID,
        INSTANCE_ID,
        EVENTGROUP_ID,
        args.want,
        args.timeout,
    )

    try:
        if await instance.wait(args.timeout):
            logger.info(
                "SUCCESS received %d/%d (last event=0x%04x)",
                len(instance.received),
                args.want,
                STATUS_EVENT_ID,
            )
            return 0
        logger.warning("TIMEOUT received %d/%d", len(instance.received), args.want)
        return 1
    finally:
        await StatusSubscriber.stop()


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(1)

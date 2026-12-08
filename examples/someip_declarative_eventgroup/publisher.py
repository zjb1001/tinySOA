#!/usr/bin/env python3
"""Publish ``status`` events from a declarative @Service.

``StatusPublisher.start(bind=SomeIPBind(...))`` builds the SOME/IP endpoint,
registers the ``get_status`` METHOD and pre-registers the ``status``
eventgroup so it is part of the SD Offer.  Each tick writes the current value
into ``self.status.values`` and calls ``notify_once``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from typing import Optional, Sequence

from tinysoa import Service, SomeIPBind

from .contract import (
    EVENTGROUP_ID,
    INSTANCE_ID,
    LOCAL_IP,
    MAJOR_VERSION,
    MINOR_VERSION,
    PUBLISHER_PORT,
    SERVICE_ID,
    SERVICE_NAME,
    STATUS_EVENT_ID,
    StatusContract,
    StatusReport,
)

logger = logging.getLogger("declarative_eventgroup.publisher")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


@Service(
    service_id=SERVICE_ID,
    name=SERVICE_NAME,
    version=(MAJOR_VERSION, MINOR_VERSION),
    instance_id=INSTANCE_ID,
)
class StatusPublisher(StatusContract):
    """Concrete publisher implementation."""

    def __init__(self) -> None:
        self._last_report: Optional[StatusReport] = None

    async def get_status(self, payload: dict) -> dict:
        if self._last_report is None:
            return {"state": "starting", "level": 0}
        return self._last_report.to_dict()

    async def publish(self, seq: int) -> StatusReport:
        report = StatusReport(state=f"ready-{seq}", level=seq)
        # Values persist on the eventgroup, so a subscriber joining later gets
        # the latest value as its initial notification.
        self.status.values[STATUS_EVENT_ID] = report.to_bytes()
        await self.status.notify_once(events=[STATUS_EVENT_ID])
        self._last_report = report
        logger.info(
            "NOTIFY eventgroup=0x%04x event=0x%04x state=%s level=%d",
            EVENTGROUP_ID,
            STATUS_EVENT_ID,
            report.state,
            report.level,
        )
        return report


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="declarative SOME/IP eventgroup publisher"
    )
    parser.add_argument(
        "--host", default=LOCAL_IP, help=f"bind address (default: {LOCAL_IP})"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=PUBLISHER_PORT,
        help=f"publisher unicast port (default: {PUBLISHER_PORT})",
    )
    parser.add_argument(
        "--count", type=int, default=20, help="notifications to send (default: 20)"
    )
    parser.add_argument(
        "--interval", type=float, default=1.0, help="seconds between notifications"
    )
    parser.add_argument(
        "--log-level", default="INFO", choices=LOG_LEVELS, help="logging verbosity"
    )
    return parser.parse_args(argv)


async def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(asctime)s.%(msecs)03d | PUBLISHER | %(message)s",
        datefmt="%H:%M:%S",
    )
    if args.count <= 0:
        logger.error("--count must be positive")
        return 2

    instance = StatusPublisher()
    await StatusPublisher.start(
        instance=instance,
        bind=SomeIPBind(local_ip=args.host, port=args.port, is_publisher=True),
    )
    logger.info(
        "publisher bound — service_id=0x%04x instance=0x%04x port=%d",
        SERVICE_ID,
        INSTANCE_ID,
        args.port,
    )

    try:
        for seq in range(args.count):
            await instance.publish(seq)
            if seq < args.count - 1:
                await asyncio.sleep(args.interval)
        await asyncio.sleep(1.0)
    finally:
        await StatusPublisher.stop()
        logger.info("publisher stopped after %d notifications", args.count)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(0)

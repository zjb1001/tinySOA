#!/usr/bin/env python3
"""SOME/IP signal ingest server — declarative @Service + @rpc.

The service class is declared with ``@Service``; its ``@rpc`` methods carry
logical method names and ids.  ``on_start`` derives the SOME/IP binding from
the declarative descriptor and registers the same methods on ``SomeIPService``,
so the application never hand-writes a method-id table for the server.

Incoming payloads are decoded from ``SignalMessage`` envelopes, stored by signal
name, and acknowledged with the original ``message_id``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from typing import Optional, Sequence

from tinysoa import Service
from tinysoa.core.errors import NotFoundError
from tinysoa.eventbus import SomeIPService

from .signal_contract import (
    INSTANCE_ID,
    LOCAL_IP,
    MAJOR_VERSION,
    MINOR_VERSION,
    SERVER_PORT,
    SERVICE_ID,
    SERVICE_NAME,
    SignalIngestContract,
    SignalMessage,
    decode_signal_message,
    server_config,
)

logger = logging.getLogger("signal.server")
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


@Service(
    service_id=SERVICE_ID,
    name=SERVICE_NAME,
    version=(MAJOR_VERSION, MINOR_VERSION),
)
class SignalIngestService(SignalIngestContract):
    """Declarative signal ingest service.

    Method names and ids are declared once by ``SignalIngestContract``'s
    ``@rpc`` decorators; this class only implements the bodies.
    """

    def __init__(
        self, server_port: int = SERVER_PORT, local_ip: str = LOCAL_IP
    ) -> None:
        self._server_port = server_port
        self._local_ip = local_ip
        self._someip_service: Optional[SomeIPService] = None
        self._last_signals: dict[str, SignalMessage] = {}

    async def on_start(self) -> None:
        descriptor = SignalIngestService.service_descriptor()
        binding = server_config(descriptor, self._server_port)
        # The SD Offer advertises this identity; the client watches the same
        # (service_id, instance_id) pair and resolves the address from it.
        logger.info(
            "server binding: service_id=0x%04x instance_id=0x%04x methods=%s port=%d",
            binding.service_id,
            binding.instance_id,
            dict(binding.methods),
            binding.server_port,
        )
        someip_service = SomeIPService(
            binding, local_ip=self._local_ip, is_publisher=True
        )
        for method in descriptor.methods:
            someip_service.register_method(method.name, getattr(self, method.name))
        self._someip_service = someip_service
        await someip_service.start()

    async def on_stop(self) -> None:
        if self._someip_service is not None:
            await self._someip_service.stop()
            self._someip_service = None

    async def ingest_signal(self, payload: dict) -> dict:
        message = decode_signal_message(payload)
        self._last_signals[message.signal.name] = message
        logger.info(
            "ingest signal=%s value=%s %s source=%s message_id=%s",
            message.signal.name,
            message.signal.value,
            message.signal.unit,
            message.source,
            message.message_id,
        )
        return {
            "accepted": True,
            "message_id": message.message_id,
            "source": message.source,
            "signal": message.signal.name,
            "value": message.signal.value,
            "unit": message.signal.unit,
            "quality": message.signal.quality,
            "timestamp_ms": message.signal.timestamp_ms,
        }

    async def get_last_signal(self, payload: dict) -> dict:
        name = payload.get("name")
        if not isinstance(name, str) or not name:
            raise NotFoundError("get_last_signal requires a signal name")
        message = self._last_signals.get(name)
        if message is None:
            raise NotFoundError(f"signal {name!r} has not been ingested")
        signal = message.signal
        return {
            "message_id": message.message_id,
            "source": message.source,
            "signal": signal.name,
            "value": signal.value,
            "unit": signal.unit,
            "quality": signal.quality,
            "timestamp_ms": signal.timestamp_ms,
        }


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SOME/IP signal ingest server")
    parser.add_argument(
        "--host", default=LOCAL_IP, help=f"bind address (default: {LOCAL_IP})"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=SERVER_PORT,
        help=f"listen port (default: {SERVER_PORT})",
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

    instance = SignalIngestService(args.port, args.host)
    try:
        descriptor = await SignalIngestService.start(instance=instance)
    except Exception as exc:
        logger.error("cannot start signal ingest service: %s", exc)
        return 1

    logger.info(
        "Signal ingest server started — service_id=0x%04x instance=0x%04x on %s:%d",
        descriptor.id,
        INSTANCE_ID,
        args.host,
        args.port,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    try:
        await stop_event.wait()
    finally:
        await SignalIngestService.stop()
        logger.info("Signal ingest server stopped")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(0)

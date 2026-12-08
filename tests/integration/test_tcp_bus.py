"""Tests for TCPEventBusBroker and the asyncio-native TCPEventBus client."""

from __future__ import annotations

import asyncio

import pytest

from tinysoa.core.errors import StateError
from tinysoa.eventbus import (
    TCPEventBus,
    TCPEventBusBroker,
    TCPEventBusClient,
    TCPEventBusServer,
    Topology,
)
from tinysoa.eventbus.message import EventMessage

pytestmark = pytest.mark.network


class TestTCPBrokerLifecycle:
    def test_broker_starts_and_stops_cleanly(self) -> None:
        broker = TCPEventBusBroker(host="127.0.0.1", port=0)
        broker.start()
        try:
            assert broker._server_sock is not None
            assert broker.port != 0
        finally:
            broker.stop()
        assert broker._server_sock is None

    def test_broker_stop_is_idempotent(self) -> None:
        broker = TCPEventBusBroker(host="127.0.0.1", port=0)
        broker.start()
        broker.stop()
        broker.stop()  # must not raise


class TestTCPClientLifecycle:
    async def test_client_start_stop(self) -> None:
        broker = TCPEventBusBroker(host="127.0.0.1", port=0)
        broker.start()
        bus = TCPEventBus(host="127.0.0.1", port=broker.port)
        try:
            await bus.start()
            assert bus.is_started
            await bus.stop()
            await bus.stop()  # idempotent
            assert not bus.is_started
        finally:
            await bus.stop()
            broker.stop()

    async def test_publish_before_start_raises(self) -> None:
        bus = TCPEventBus(host="127.0.0.1", port=1)
        with pytest.raises(StateError):
            await bus.publish(EventMessage(topic="test.tcp", payload={}))
        with pytest.raises(StateError):
            bus.subscribe("test.tcp", _noop_handler)


class TestTCPPubSubDelivery:
    async def test_publish_subscribe_delivers_message(self) -> None:
        broker = TCPEventBusBroker(host="127.0.0.1", port=0)
        broker.start()
        sub_bus = TCPEventBus(host="127.0.0.1", port=broker.port)
        pub_bus = TCPEventBus(host="127.0.0.1", port=broker.port)
        try:
            await sub_bus.start()
            await pub_bus.start()

            received: list[EventMessage] = []
            delivered = asyncio.Event()

            async def handler(message: EventMessage) -> None:
                received.append(message)
                delivered.set()

            sub = sub_bus.subscribe("test.tcp", handler)
            await asyncio.sleep(0.3)  # let the subscription reach the broker

            message = EventMessage(topic="test.tcp", payload={"v": 1})
            await pub_bus.publish(message)
            await asyncio.wait_for(delivered.wait(), timeout=2.0)

            assert len(received) == 1
            assert received[0].topic == "test.tcp"
            assert received[0].payload == {"v": 1}

            sub_bus.unsubscribe(sub)
            assert sub_bus.get_subscribers_count("test.tcp") == 0
        finally:
            await sub_bus.stop()
            await pub_bus.stop()
            broker.stop()


class TestTCPNamingAndTopology:
    def test_legacy_aliases_still_resolve(self) -> None:
        assert TCPEventBusClient is TCPEventBus
        assert TCPEventBusServer is TCPEventBusBroker

    def test_topology_is_broker(self) -> None:
        assert TCPEventBus.topology is Topology.BROKER
        assert TCPEventBusBroker.topology is Topology.BROKER


class TestTCPHeartbeat:
    async def test_client_stays_connected_with_real_broker(self) -> None:
        broker = TCPEventBusBroker(host="127.0.0.1", port=0)
        broker.start()
        bus = TCPEventBus(
            host="127.0.0.1",
            port=broker.port,
            connect_timeout=1.0,
            heartbeat_interval=0.05,
            heartbeat_timeout=0.5,
        )
        try:
            await bus.start()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 0.3
            while loop.time() < deadline:
                assert bus.is_started
                await asyncio.sleep(0.02)
            assert bus.is_started
        finally:
            await bus.stop()
            broker.stop()

    async def test_silent_peer_triggers_heartbeat_timeout(self) -> None:
        async def _silent(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            try:
                await reader.read()
            finally:
                writer.close()

        server = await asyncio.start_server(_silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        bus = TCPEventBus(
            host="127.0.0.1",
            port=port,
            connect_timeout=1.0,
            heartbeat_interval=0.01,
            heartbeat_timeout=0.03,
        )
        try:
            await bus.start()
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 1.0
            while bus.is_started and loop.time() < deadline:
                await asyncio.sleep(0.01)
            assert not bus.is_started
        finally:
            await bus.stop()
            server.close()
            await server.wait_closed()


class TestTCPConnectionObservability:
    async def test_state_and_reconnect_count_across_broker_restart(self) -> None:
        broker = TCPEventBusBroker(host="127.0.0.1", port=0)
        broker.start()
        port = broker.port
        bus = TCPEventBus(
            host="127.0.0.1",
            port=port,
            connect_timeout=1.0,
            reconnect_attempts=20,
            reconnect_backoff=0.02,
            reconnect_max_delay=0.05,
        )
        restarted: TCPEventBusBroker | None = None
        try:
            await bus.start()
            assert bus.connection_state == "connected"
            assert bus.is_connected
            assert bus.reconnect_count == 0
            assert bus.last_error is None

            broker.stop()
            await _wait_until(
                lambda: bus.connection_state == "connecting"
                and bus.last_error is not None,
                timeout=2.0,
            )
            assert not bus.is_connected
            assert bus.last_error is not None

            restarted = TCPEventBusBroker(host="127.0.0.1", port=port)
            restarted.start()
            await _wait_until(
                lambda: bus.connection_state == "connected"
                and bus.reconnect_count >= 1,
                timeout=5.0,
            )
            assert bus.is_connected
            assert bus.last_error is None
        finally:
            await bus.stop()
            if restarted is not None:
                restarted.stop()
            broker.stop()

        assert bus.connection_state == "stopped"
        assert not bus.is_connected

    async def test_heartbeat_timeout_is_observable_and_recovers(self) -> None:
        writers: set[asyncio.StreamWriter] = set()

        async def _silent(
            reader: asyncio.StreamReader, writer: asyncio.StreamWriter
        ) -> None:
            writers.add(writer)
            try:
                await reader.read()
            finally:
                writer.close()

        server = await asyncio.start_server(_silent, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        bus = TCPEventBus(
            host="127.0.0.1",
            port=port,
            connect_timeout=1.0,
            reconnect_attempts=20,
            reconnect_backoff=0.02,
            reconnect_max_delay=0.05,
            heartbeat_interval=0.05,
            heartbeat_timeout=0.25,
        )
        try:
            await bus.start()
            assert bus.connection_state == "connected"

            await _wait_until(
                lambda: bus.last_error is not None
                and "heartbeat timed out" in bus.last_error,
                timeout=2.0,
            )
            assert not bus.is_connected

            await _wait_until(
                lambda: bus.connection_state == "connected"
                and bus.reconnect_count >= 1,
                timeout=5.0,
            )
            assert bus.is_connected
            assert bus.last_error is None
        finally:
            await bus.stop()
            for writer in writers:
                writer.close()
            server.close()
            await server.wait_closed()


async def _wait_until(predicate, timeout: float = 1.0) -> None:  # type: ignore[no-untyped-def]
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.005)


async def _noop_handler(_message: EventMessage) -> None:
    return None

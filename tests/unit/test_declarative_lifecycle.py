"""Declarative lifecycle scope: loop-safe locks and reset()."""

from __future__ import annotations

import pytest

from tinysoa import Service
from tinysoa.core.errors import StateError
from tinysoa.core.model import ServiceStatus
from tinysoa.runtime import Container, LifecycleManager


@Service(service_id=0x7102)
class CrossLoopService:
    """Module-level class reused by two tests running on different loops."""


async def test_cross_loop_start_stop_on_first_loop() -> None:
    container = Container()
    await CrossLoopService.start(container)

    assert CrossLoopService.service_descriptor().status is ServiceStatus.RUNNING
    await CrossLoopService.stop()


async def test_cross_loop_start_stop_on_second_loop() -> None:
    container = Container()
    await CrossLoopService.start(container)

    assert CrossLoopService.service_descriptor().status is ServiceStatus.RUNNING
    await CrossLoopService.stop()


async def test_reset_clears_runtime_state() -> None:
    @Service(service_id=0x7101)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)
    first = S()
    await S.start(instance=first, lifecycle=manager)
    await S.stop(lifecycle=manager)

    metadata = S.service_metadata()
    assert metadata.instance is first

    descriptor = await S.reset()

    assert descriptor.status is ServiceStatus.STOPPED
    assert metadata.instance is None
    assert metadata.lifecycle is None
    assert metadata.bind is None
    assert not metadata.bound_eventgroups

    second = S()
    await S.start(instance=second, lifecycle=manager)
    assert metadata.instance is second
    await S.stop(lifecycle=manager)
    await S.reset()


async def test_reset_rejects_running_service() -> None:
    @Service(service_id=0x7103)
    class S:
        pass

    container = Container()
    manager = LifecycleManager(container)
    await S.start(lifecycle=manager)

    with pytest.raises(StateError, match="stop the service"):
        await S.reset()

    await S.stop(lifecycle=manager)
    await S.reset()

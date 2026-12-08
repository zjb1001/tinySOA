"""Failure model: business errors, idempotent metadata, retry/breaker semantics."""

from __future__ import annotations

from typing import Any

import pytest

from tinysoa import Service, rpc
from tinysoa.api.service_api import MethodSelector, ServiceInvoker, ServiceSelector
from tinysoa.core.errors import (
    BusinessError,
    DecodeError,
    RemoteError,
    TinySOAError,
    UnavailableError,
    ValidationError,
)
from tinysoa.core.model import Message, Method
from tinysoa.core.model import Service as ServiceModel
from tinysoa.policies.circuit_breaker import CircuitBreaker, CircuitBreakerState
from tinysoa.policies.retry import RetryPolicy
from tinysoa.runtime import ServiceProxy, ServiceProxyConfig

ERROR_TYPES = (
    UnavailableError,
    DecodeError,
    RemoteError,
    BusinessError,
)


@pytest.mark.parametrize("error_type", ERROR_TYPES)
def test_error_taxonomy_descends_from_tinysoa_error(error_type: type) -> None:
    assert issubclass(error_type, TinySOAError)


def test_method_idempotent_default_and_validation() -> None:
    assert Method("add", 1).idempotent is False
    assert Method("add", 1, idempotent=True).idempotent is True

    with pytest.raises(ValidationError, match="idempotent"):
        Method("add", 1, idempotent="yes")  # type: ignore[arg-type]


async def test_rpc_idempotent_metadata_reaches_descriptor() -> None:
    @Service(service_id=0x7301)
    class S:
        @rpc(method_id=1, idempotent=True)
        async def add(self) -> int:
            return 1

        @rpc(method_id=2)
        async def ping(self) -> str:
            return "pong"

    methods = {method.name: method for method in S.service_descriptor().methods}
    assert methods["add"].idempotent is True
    assert methods["ping"].idempotent is False

    with pytest.raises(ValidationError, match="idempotent"):

        @rpc(method_id=3, idempotent="yes")  # type: ignore[arg-type]
        async def bad(self) -> None:
            return None


async def test_retry_never_retries_business_error() -> None:
    attempts = 0

    async def reject() -> None:
        nonlocal attempts
        attempts += 1
        raise BusinessError("out of stock")

    with pytest.raises(BusinessError, match="out of stock"):
        await RetryPolicy(max_attempts=3, retry_on=(Exception,)).run(reject)

    assert attempts == 1


async def test_retry_reraises_non_retryable_original() -> None:
    attempts = 0

    async def fail() -> None:
        nonlocal attempts
        attempts += 1
        raise KeyError("not retryable")

    with pytest.raises(KeyError, match="not retryable"):
        await RetryPolicy(
            max_attempts=3,
            retry_on=(ValueError,),
            backoff=lambda _attempt: 0.0,
        ).run(fail)

    assert attempts == 1


async def test_retry_still_retries_generic_error() -> None:
    attempts = 0

    async def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ValueError("transient")
        return "ok"

    result = await RetryPolicy(max_attempts=3, backoff=lambda _attempt: 0.0).run(flaky)

    assert result == "ok"
    assert attempts == 3


async def test_breaker_ignores_business_error() -> None:
    breaker = CircuitBreaker(failure_threshold=1, recovery_timeout=60.0)

    async def reject() -> None:
        raise BusinessError("invalid order")

    for _ in range(3):
        with pytest.raises(BusinessError):
            await breaker.call(reject)

    assert breaker.state is CircuitBreakerState.CLOSED
    assert breaker.failure_count == 0

    async def fail() -> None:
        raise RuntimeError("infrastructure")

    with pytest.raises(RuntimeError):
        await breaker.call(fail)
    assert breaker.state is CircuitBreakerState.OPEN


async def test_proxy_does_not_retry_business_error() -> None:
    service = ServiceModel(
        name="calc", id=0x7302, version="1.0.0", methods=[Method("add", 1)]
    )

    class RejectingInvoker(ServiceInvoker):
        def __init__(self) -> None:
            self.calls = 0

        async def invoke(
            self,
            service: ServiceSelector,
            method: MethodSelector,
            payload: Any,
            *,
            headers: Any = None,
            timeout: Any = None,
        ) -> Message:
            self.calls += 1
            raise BusinessError("rejected")

    invoker = RejectingInvoker()
    proxy = ServiceProxy(
        service,
        invoker,
        ServiceProxyConfig(
            max_attempts=3,
            retry_backoff=lambda _attempt: 0.0,
            failure_threshold=1,
        ),
    )

    with pytest.raises(BusinessError, match="rejected"):
        await proxy.call("add", {})

    assert invoker.calls == 1
    assert proxy.circuit_breaker.state is CircuitBreakerState.CLOSED

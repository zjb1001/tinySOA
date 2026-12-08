"""Token-bucket rate limiting interceptor."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import pytest

from tinysoa.core.errors import (
    BusinessError,
    InvalidMethodIdentityError,
    RateLimitExceededError,
    ValidationError,
)
from tinysoa.core.model import Message, Method, Service
from tinysoa.obs.interceptors import (
    AuthInterceptor,
    RateLimitInterceptor,
    _TokenBucket,
)
from tinysoa.policies.circuit_breaker import CircuitBreakerState
from tinysoa.runtime.proxy import ServiceProxy, ServiceProxyConfig
from tinysoa.spi import InterceptorChain, InvocationContext

SERVICE = Service(
    name="calc",
    id=0x1234,
    version="1.0.0",
    methods=[Method("add", 1), Method("mul", 2)],
)


class FakeClock:
    def __init__(self, now: float = 0.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _context(
    method_name: str = "add",
    token: str | None = None,
    service: Service = SERVICE,
) -> InvocationContext:
    method = next(item for item in service.methods if item.name == method_name)
    headers = {} if token is None else {"Authorization": token}
    return InvocationContext(
        service=service,
        method=method,
        request=Message(payload={}, headers=headers),
    )


async def _terminal(context: InvocationContext) -> None:
    context.set_response(Message(payload={"ok": True}))


async def test_burst_then_reject() -> None:
    clock = FakeClock()
    limiter = RateLimitInterceptor(rate=1, burst=2, clock=clock)
    calls: list[str] = []

    async def next_invoker(context: InvocationContext) -> None:
        calls.append("called")
        context.set_response(Message(payload={"ok": True}))

    for _ in range(2):
        context = _context()
        await limiter.intercept(context, next_invoker)
        assert context.error is None

    rejected = _context()
    await limiter.intercept(rejected, next_invoker)

    assert len(calls) == 2
    assert isinstance(rejected.error, RateLimitExceededError)
    assert isinstance(rejected.error, BusinessError)


async def test_refill_and_cap() -> None:
    clock = FakeClock()
    limiter = RateLimitInterceptor(rate=1, burst=2, clock=clock)

    for _ in range(2):
        await limiter.intercept(_context(), _terminal)

    blocked = _context()
    await limiter.intercept(blocked, _terminal)
    assert isinstance(blocked.error, RateLimitExceededError)

    clock.advance(0.5)
    blocked = _context()
    await limiter.intercept(blocked, _terminal)
    assert isinstance(blocked.error, RateLimitExceededError)

    clock.advance(0.5)
    allowed = _context()
    await limiter.intercept(allowed, _terminal)
    assert allowed.error is None

    clock.advance(100)
    for _ in range(2):
        allowed = _context()
        await limiter.intercept(allowed, _terminal)
        assert allowed.error is None
    blocked = _context()
    await limiter.intercept(blocked, _terminal)
    assert isinstance(blocked.error, RateLimitExceededError)


async def test_per_method_isolation() -> None:
    clock = FakeClock()
    limiter = RateLimitInterceptor(rate=1, burst=1, clock=clock)

    add = _context("add")
    await limiter.intercept(add, _terminal)
    assert add.error is None

    add_again = _context("add")
    await limiter.intercept(add_again, _terminal)
    assert isinstance(add_again.error, RateLimitExceededError)

    other_method = _context("mul")
    await limiter.intercept(other_method, _terminal)
    assert other_method.error is None

    # Name-forged and id-forged Method objects must resolve to the canonical
    # method and cannot get a fresh bucket.
    for candidate in (
        Method("add", 999),
        Method("fresh", 1),
        Method(["x"], 1),
    ):
        forged = InvocationContext(
            service=SERVICE,
            method=candidate,
            request=Message(payload={}),
        )
        await limiter.intercept(forged, _terminal)
        assert isinstance(forged.error, RateLimitExceededError), candidate

    # Fully unknown methods share one bounded fallback bucket per service.
    fallback_limiter = RateLimitInterceptor(rate=1, burst=1, clock=FakeClock())
    first_unknown = InvocationContext(
        service=SERVICE,
        method=Method("unknown-1", 1001),
        request=Message(payload={}),
    )
    second_unknown = InvocationContext(
        service=SERVICE,
        method=Method("unknown-2", 1002),
        request=Message(payload={}),
    )
    await fallback_limiter.intercept(first_unknown, _terminal)
    assert first_unknown.error is None
    await fallback_limiter.intercept(second_unknown, _terminal)
    assert isinstance(second_unknown.error, RateLimitExceededError)

    other_service = Service(
        name="other",
        id=0x5678,
        version="1.0.0",
        methods=[Method("add", 1)],
    )
    isolated = _context(service=other_service)
    await limiter.intercept(isolated, _terminal)
    assert isolated.error is None


async def test_conflicting_method_identity_rejected_without_token_use() -> None:
    limiter = RateLimitInterceptor(rate=1, burst=1, clock=FakeClock())

    conflict = InvocationContext(
        service=SERVICE,
        method=Method("mul", 1),  # name says mul, id says add
        request=Message(payload={}),
    )
    calls: list[str] = []

    async def next_invoker(context: InvocationContext) -> None:
        calls.append("called")
        context.set_response(Message(payload={"ok": True}))

    await limiter.intercept(conflict, next_invoker)
    assert isinstance(conflict.error, InvalidMethodIdentityError)
    assert isinstance(conflict.error, BusinessError)
    assert calls == []

    # The rejected invocation must not consume either method's token.
    for method_name in ("add", "mul"):
        context = _context(method_name)
        await limiter.intercept(context, _terminal)
        assert context.error is None


async def test_per_service_shares_methods() -> None:
    clock = FakeClock()
    limiter = RateLimitInterceptor(rate=1, burst=1, per_method=False, clock=clock)

    add = _context("add")
    await limiter.intercept(add, _terminal)
    assert add.error is None

    mul = _context("mul")
    await limiter.intercept(mul, _terminal)
    assert isinstance(mul.error, RateLimitExceededError)

    other_service = Service(
        name="other",
        id=0x5678,
        version="1.0.0",
        methods=[Method("add", 1)],
    )
    isolated = _context(service=other_service)
    await limiter.intercept(isolated, _terminal)
    assert isolated.error is None


async def test_auth_runs_before_rate_limit() -> None:
    clock = FakeClock()
    chain = InterceptorChain(_terminal)
    chain.add_interceptor(
        RateLimitInterceptor(rate=1, burst=1, priority=6, clock=clock)
    )
    chain.add_interceptor(AuthInterceptor(required_token="secret", priority=5))

    denied = _context(token="wrong")
    await chain.invoke(denied)
    assert denied.error is not None
    assert "Unauthorized" in str(denied.error)

    allowed = _context(token="secret")
    await chain.invoke(allowed)
    assert allowed.error is None

    limited = _context(token="secret")
    await chain.invoke(limited)
    assert isinstance(limited.error, RateLimitExceededError)


async def test_downstream_error_still_consumes_token() -> None:
    clock = FakeClock()
    limiter = RateLimitInterceptor(rate=1, burst=1, clock=clock)

    async def failing(_context: InvocationContext) -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await limiter.intercept(_context(), failing)

    blocked = _context()
    await limiter.intercept(blocked, _terminal)
    assert isinstance(blocked.error, RateLimitExceededError)


def test_token_bucket_is_thread_safe() -> None:
    bucket = _TokenBucket(rate=1e-9, burst=5, clock=lambda: 0.0)

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: bucket.try_acquire((1, 1)), range(20)))

    assert sum(results) == 5
    assert len(results) == 20


@pytest.mark.parametrize(
    "kwargs",
    [
        {"rate": None},
        {"rate": 0},
        {"rate": -1},
        {"rate": True},
        {"rate": float("nan")},
        {"rate": float("inf")},
        {"rate": "10"},
        {"rate": 1, "burst": 0},
        {"rate": 1, "burst": -1},
        {"rate": 1, "burst": True},
        {"rate": 1, "burst": 1.5},
        {"rate": 1, "burst": 10**400},
        {"rate": 1, "per_method": 1},
        {"rate": 1, "priority": True},
        {"rate": 1, "clock": None},
    ],
)
def test_constructor_validation(kwargs: dict) -> None:  # type: ignore[type-arg]
    with pytest.raises(ValidationError):
        RateLimitInterceptor(**kwargs)


def test_default_burst_follows_rate() -> None:
    limiter = RateLimitInterceptor(rate=2.5)
    assert limiter.burst == 3
    assert limiter.priority == 6
    assert limiter.per_method is True


async def test_proxy_propagates_rejection_without_breaker_trip() -> None:
    class FakeInvoker:
        def __init__(self) -> None:
            self.calls = 0

        async def invoke(self, service, method, payload, **kwargs):  # type: ignore[no-untyped-def]
            self.calls += 1
            return Message(payload={"ok": True})

    invoker = FakeInvoker()
    limiter = RateLimitInterceptor(rate=1, burst=1, clock=FakeClock())
    proxy = ServiceProxy(
        SERVICE,
        invoker,  # type: ignore[arg-type]
        ServiceProxyConfig(
            max_attempts=3,
            failure_threshold=1,
            retry_backoff=lambda _: 0,
            interceptors=(limiter,),
        ),
    )

    await proxy.call("add", {})
    with pytest.raises(RateLimitExceededError):
        await proxy.call("add", {})

    assert invoker.calls == 1
    assert proxy._breaker.state is CircuitBreakerState.CLOSED


async def test_proxy_retry_consumes_one_token_per_attempt() -> None:
    class FlakyInvoker:
        def __init__(self) -> None:
            self.calls = 0

        async def invoke(self, service, method, payload, **kwargs):  # type: ignore[no-untyped-def]
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("transient")
            return Message(payload={"ok": True})

    invoker = FlakyInvoker()
    limiter = RateLimitInterceptor(rate=1, burst=2, clock=FakeClock())
    proxy = ServiceProxy(
        SERVICE,
        invoker,  # type: ignore[arg-type]
        ServiceProxyConfig(
            max_attempts=2,
            retry_backoff=lambda _: 0,
            interceptors=(limiter,),
        ),
    )

    response = await proxy.call("add", {})
    assert response.payload == {"ok": True}
    assert invoker.calls == 2

    with pytest.raises(RateLimitExceededError):
        await proxy.call("add", {})
    assert invoker.calls == 2

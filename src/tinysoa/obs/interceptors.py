"""Built-in interceptor implementations.

These live in the observability layer (not ``spi``) so the SPI contract
modules stay free of implementation dependencies.  ``TracingInterceptor`` is
re-exported from :mod:`tinysoa.obs.tracing`.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from tinysoa.core.errors import (
    InvalidMethodIdentityError,
    RateLimitExceededError,
    ValidationError,
)
from tinysoa.obs.metrics import MetricsCollector, get_metrics_collector
from tinysoa.obs.tracing import TracingInterceptor
from tinysoa.spi.interceptor import Interceptor, InvocationContext, Invoker


class LoggingInterceptor(Interceptor):
    """Simple logging interceptor for demonstration."""

    def __init__(self, priority: int = 10):
        self._priority = priority
        self.logs: List[str] = []  # For testing

    @property
    def priority(self) -> int:
        return self._priority

    async def intercept(
        self, context: InvocationContext, next_invoker: Invoker
    ) -> None:
        self.logs.append(f"[LOG] Before: {context.service.name}.{context.method.name}")
        await next_invoker(context)
        if context.error:
            self.logs.append(f"[LOG] Error: {context.error}")
        else:
            self.logs.append(
                f"[LOG] After: {context.service.name}.{context.method.name}"
            )


class MetricsInterceptor(Interceptor):
    """Metrics collection interceptor."""

    def __init__(
        self, priority: int = 20, collector: Optional[MetricsCollector] = None
    ):
        self._priority = priority
        self._collector = collector or get_metrics_collector()

    @property
    def priority(self) -> int:
        return self._priority

    async def intercept(
        self, context: InvocationContext, next_invoker: Invoker
    ) -> None:
        service_name = context.service.name
        method_name = context.method.name
        labels = {"service": service_name, "method": method_name}

        # Track active calls
        active_gauge = self._collector.gauge("rpc_active_calls", labels)
        active_gauge.inc()

        try:
            await next_invoker(context)
        finally:
            active_gauge.dec()

            # Track total calls
            self._collector.counter("rpc_calls_total", labels).inc()

            # Track errors
            if context.error:
                self._collector.counter("rpc_errors_total", labels).inc()

            # Track duration
            if context.duration_ms:
                self._collector.histogram("rpc_duration_ms", labels).observe(
                    context.duration_ms
                )


class AuthInterceptor(Interceptor):
    """Authentication interceptor (demo)."""

    def __init__(self, required_token: str, priority: int = 5):
        self._priority = priority
        self._required_token = required_token

    @property
    def priority(self) -> int:
        return self._priority

    async def intercept(
        self, context: InvocationContext, next_invoker: Invoker
    ) -> None:
        token = context.request.headers.get("Authorization")
        if token != self._required_token:
            context.set_error(Exception("Unauthorized"))
            return

        await next_invoker(context)


_BucketKey = Tuple[object, ...]


class _TokenBucket:
    """Thread-safe token bucket shared by all keys of one interceptor."""

    def __init__(self, rate: float, burst: int, clock: Callable[[], float]) -> None:
        self._rate = rate
        self._burst = burst
        self._clock = clock
        self._lock = threading.Lock()
        self._state: Dict[_BucketKey, Tuple[float, float]] = {}

    def try_acquire(self, key: _BucketKey) -> bool:
        with self._lock:
            now = self._clock()
            tokens, last = self._state.get(key, (float(self._burst), now))
            if now > last:
                tokens = min(float(self._burst), tokens + (now - last) * self._rate)
                last = now
            if tokens >= 1.0:
                self._state[key] = (tokens - 1.0, last)
                return True
            self._state[key] = (tokens, last)
            return False


class RateLimitInterceptor(Interceptor):
    """Token-bucket rate limiter keyed by service or service.method."""

    def __init__(
        self,
        rate: float,
        burst: Optional[int] = None,
        per_method: bool = True,
        priority: int = 6,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if isinstance(rate, bool) or not isinstance(rate, (int, float)):
            raise ValidationError("rate must be a positive number of tokens/second")
        try:
            rate_value = float(rate)
        except OverflowError as exc:
            raise ValidationError(
                "rate must be a positive finite number of tokens/second"
            ) from exc
        if not math.isfinite(rate_value) or rate_value <= 0:
            raise ValidationError(
                "rate must be a positive finite number of tokens/second"
            )

        if burst is None:
            burst = max(1, math.ceil(rate_value))
        elif isinstance(burst, bool) or not isinstance(burst, int) or burst < 1:
            raise ValidationError("burst must be a positive integer")
        else:
            try:
                float(burst)
            except OverflowError as exc:
                raise ValidationError(
                    "burst must be a representable positive integer"
                ) from exc
        if not isinstance(per_method, bool):
            raise ValidationError("per_method must be a boolean")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise ValidationError("interceptor priority must be an integer")
        if not callable(clock):
            raise ValidationError("clock must be callable")

        self._rate = rate_value
        self._burst = burst
        self._per_method = per_method
        self._priority = priority
        self._bucket = _TokenBucket(rate_value, burst, clock)

    @property
    def priority(self) -> int:
        return self._priority

    @property
    def rate(self) -> float:
        return self._rate

    @property
    def burst(self) -> int:
        return self._burst

    @property
    def per_method(self) -> bool:
        return self._per_method

    async def intercept(
        self, context: InvocationContext, next_invoker: Invoker
    ) -> None:
        if self._per_method:
            # Resolve identity from the service descriptor; never trust
            # caller-supplied id/name fields for bucket identity.
            methods = getattr(context.service, "methods", ())
            by_id = next(
                (item for item in methods if item.id == context.method.id),
                None,
            )
            name = context.method.name
            by_name = (
                next((item for item in methods if item.name == name), None)
                if isinstance(name, str)
                else None
            )
            if by_id is not None and by_name is not None and by_id.id != by_name.id:
                # Invokers differ on id-vs-name precedence; charging either
                # bucket would let a forged Method bypass the other.
                context.set_error(
                    InvalidMethodIdentityError(
                        f"ambiguous method identity for "
                        f"{context.service.name}.{context.method.name!r}"
                    )
                )
                return
            canonical = by_id if by_id is not None else by_name
            # Unknown methods of one service share a single bounded bucket.
            key: _BucketKey = (
                context.service.id,
                canonical.id if canonical is not None else -1,
            )
        else:
            key = (context.service.id,)
        if not self._bucket.try_acquire(key):
            context.set_error(
                RateLimitExceededError(
                    f"rate limit exceeded for "
                    f"{context.service.name}.{context.method.name}"
                )
            )
            return
        await next_invoker(context)


__all__ = [
    "AuthInterceptor",
    "LoggingInterceptor",
    "MetricsInterceptor",
    "RateLimitInterceptor",
    "TracingInterceptor",
]

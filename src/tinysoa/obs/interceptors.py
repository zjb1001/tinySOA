"""Built-in interceptor implementations.

These live in the observability layer (not ``spi``) so the SPI contract
modules stay free of implementation dependencies.  ``TracingInterceptor`` is
re-exported from :mod:`tinysoa.obs.tracing`.
"""

from __future__ import annotations

from typing import List, Optional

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


__all__ = [
    "AuthInterceptor",
    "LoggingInterceptor",
    "MetricsInterceptor",
    "TracingInterceptor",
]

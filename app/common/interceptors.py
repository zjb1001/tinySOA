"""Interceptor construction and one custom interceptor.

Built-in types are resolved by the framework registry; the app only keeps its
audit interceptor and the observability gating/bundle bookkeeping.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from tinysoa.config import Config
from tinysoa.obs.interceptors import MetricsInterceptor, TracingInterceptor
from tinysoa.obs.metrics import MetricsCollector
from tinysoa.runtime.interceptor_registry import (
    InterceptorResources,
    default_registry,
)
from tinysoa.spi.interceptor import Interceptor, InvocationContext, Invoker


class AuditInterceptor(Interceptor):
    """Record one before/after pair per attempt through the interceptor chain.

    Priority 1 makes it the outermost interceptor, but the chain itself runs
    inside ServiceProxy's retry/timeout/breaker stack, so a timed-out attempt
    is cancelled before ``context.error`` can be set.  The ``finally`` block
    still emits a closing ``cancelled`` line for that attempt and never
    swallows the cancellation.
    """

    def __init__(self) -> None:
        self.entries: List[str] = []

    @property
    def priority(self) -> int:
        return 1

    async def intercept(
        self, context: InvocationContext, next_invoker: Invoker
    ) -> None:
        target = f"{context.service.name}.{context.method.name}"
        self.entries.append(f"-> {target}")
        completed = False
        try:
            await next_invoker(context)
            completed = True
        finally:
            duration = context.duration_ms
            suffix = f" {duration:.2f}ms" if duration is not None else ""
            if context.error is not None:
                status = "error"
            elif completed:
                status = "ok"
            else:
                status = "cancelled"
            self.entries.append(f"<- {target} {status}{suffix}")


@dataclass
class InterceptorBundle:
    """Built interceptors plus references used by the run summary."""

    interceptors: Tuple[Interceptor, ...] = field(default_factory=tuple)
    audit: Optional[AuditInterceptor] = None
    tracing: Optional[TracingInterceptor] = None
    metrics: Optional[MetricsInterceptor] = None


def build_interceptors(
    config: Config, collector: MetricsCollector
) -> InterceptorBundle:
    """Instantiate the configured interceptors in declaration order."""
    bundle = InterceptorBundle()
    built: List[Interceptor] = []
    resources = InterceptorResources(metrics=collector)

    for entry in config.interceptors:
        kind = entry.type.lower().strip()
        if kind == "audit":
            audit = AuditInterceptor()
            bundle.audit = audit
            built.append(audit)
            continue
        if kind == "metrics" and not config.observability.enable_metrics:
            continue
        if kind == "tracing" and not config.observability.enable_tracing:
            continue

        interceptor = default_registry.build((entry,), resources=resources)[0]
        if isinstance(interceptor, MetricsInterceptor):
            bundle.metrics = interceptor
        elif isinstance(interceptor, TracingInterceptor):
            bundle.tracing = interceptor
        built.append(interceptor)

    bundle.interceptors = tuple(built)
    return bundle

"""Interceptor construction and one custom interceptor.

The framework exposes interceptor classes but no name-to-class registry, so the
app maps the ``interceptors[].type`` strings from configuration here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

from tinysoa.config import Config
from tinysoa.core.errors import ValidationError
from tinysoa.obs.metrics import MetricsCollector
from tinysoa.obs.tracing import TracingInterceptor
from tinysoa.spi.interceptor import (
    Interceptor,
    InvocationContext,
    Invoker,
    LoggingInterceptor,
    MetricsInterceptor,
)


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


def _priority(options: Any, default: int) -> int:
    raw = options.get("priority", default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValidationError("interceptor priority must be an integer")
    return raw


def build_interceptors(
    config: Config, collector: MetricsCollector
) -> InterceptorBundle:
    """Instantiate the configured interceptors in declaration order."""
    bundle = InterceptorBundle()
    built: List[Interceptor] = []

    for entry in config.interceptors:
        kind = entry.type.lower().strip()
        if kind == "audit":
            audit = AuditInterceptor()
            bundle.audit = audit
            built.append(audit)
        elif kind == "logging":
            built.append(LoggingInterceptor(priority=_priority(entry.options, 10)))
        elif kind == "metrics":
            if not config.observability.enable_metrics:
                continue
            metrics = MetricsInterceptor(
                priority=_priority(entry.options, 20), collector=collector
            )
            bundle.metrics = metrics
            built.append(metrics)
        elif kind == "tracing":
            if not config.observability.enable_tracing:
                continue
            tracing = TracingInterceptor(priority=_priority(entry.options, 15))
            bundle.tracing = tracing
            built.append(tracing)
        else:
            raise ValidationError(f"Unknown interceptor type: {entry.type!r}")

    bundle.interceptors = tuple(built)
    return bundle

"""Name-to-factory registry for framework interceptors.

This module lives in the runtime composition layer: it knows the built-in
implementations in :mod:`tinysoa.obs.interceptors` while the SPI contract
module stays dependency-free.  The import graph is acyclic:

``runtime.interceptor_registry -> obs.interceptors -> obs.tracing -> spi.interceptor``
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Mapping,
    Optional,
    Sequence,
    Tuple,
)

from tinysoa.core.errors import DuplicateError, ValidationError
from tinysoa.obs.interceptors import (
    AuthInterceptor,
    LoggingInterceptor,
    MetricsInterceptor,
    RateLimitInterceptor,
    TracingInterceptor,
)
from tinysoa.spi.interceptor import Interceptor

if TYPE_CHECKING:
    from tinysoa.config.schema import InterceptorConfig
    from tinysoa.obs.metrics import MetricsCollector


@dataclass(frozen=True)
class InterceptorResources:
    """Framework dependencies injected into built-in factories."""

    metrics: Optional["MetricsCollector"] = None


InterceptorFactory = Callable[[Mapping[str, Any], InterceptorResources], Interceptor]


def _normalize(name: str) -> str:
    return name.strip().lower()


def _priority(options: Mapping[str, Any], default: int) -> int:
    raw = options.get("priority", default)
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValidationError("interceptor priority must be an integer")
    return raw


def _logging_factory(
    options: Mapping[str, Any], resources: InterceptorResources
) -> Interceptor:
    return LoggingInterceptor(priority=_priority(options, 10))


def _metrics_factory(
    options: Mapping[str, Any], resources: InterceptorResources
) -> Interceptor:
    return MetricsInterceptor(
        priority=_priority(options, 20),
        collector=resources.metrics,
    )


def _tracing_factory(
    options: Mapping[str, Any], resources: InterceptorResources
) -> Interceptor:
    return TracingInterceptor(priority=_priority(options, 15))


def _auth_factory(
    options: Mapping[str, Any], resources: InterceptorResources
) -> Interceptor:
    token = options.get("required_token", options.get("token"))
    if not isinstance(token, str) or not token:
        raise ValidationError(
            "auth interceptor requires a non-empty 'required_token' "
            "(or 'token') option"
        )
    return AuthInterceptor(required_token=token, priority=_priority(options, 5))


def _rate_limit_factory(
    options: Mapping[str, Any], resources: InterceptorResources
) -> Interceptor:
    rate = options.get("rate")
    if rate is None:
        raise ValidationError(
            "rate_limit interceptor requires a 'rate' option (tokens per second)"
        )
    return RateLimitInterceptor(
        rate=rate,
        burst=options.get("burst"),
        per_method=options.get("per_method", True),
        priority=_priority(options, 6),
    )


class InterceptorRegistry:
    """Maps configured interceptor type names to fresh instances."""

    def __init__(self) -> None:
        self._factories: dict[str, InterceptorFactory] = {}

    def register(self, name: str, factory: InterceptorFactory) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValidationError("interceptor name must be a non-empty string")
        if not callable(factory):
            raise ValidationError("interceptor factory must be callable")
        key = _normalize(name)
        if key in self._factories:
            raise DuplicateError(f"Interceptor type already registered: {name!r}")
        self._factories[key] = factory

    def resolve(self, name: str) -> InterceptorFactory:
        if not isinstance(name, str):
            raise ValidationError("interceptor type must be a string")
        try:
            return self._factories[_normalize(name)]
        except KeyError:
            known = ", ".join(self.names())
            raise ValidationError(
                f"Unknown interceptor type: {name!r}; known types: {known}"
            ) from None

    def names(self) -> Tuple[str, ...]:
        return tuple(sorted(self._factories))

    def build(
        self,
        entries: Sequence["InterceptorConfig"],
        resources: Optional[InterceptorResources] = None,
    ) -> Tuple[Interceptor, ...]:
        if resources is None:
            resources = InterceptorResources()

        built: list[Interceptor] = []
        for entry in entries:
            entry_type = getattr(entry, "type", None)
            options = getattr(entry, "options", None)
            if not isinstance(entry_type, str) or not entry_type.strip():
                raise ValidationError("interceptor type must be a non-empty string")
            if not isinstance(options, Mapping):
                raise ValidationError("interceptor options must be a mapping")

            interceptor = self.resolve(entry_type)(options, resources)
            if not isinstance(interceptor, Interceptor):
                raise ValidationError(
                    f"interceptor factory for {entry_type!r} did not return "
                    "an Interceptor"
                )
            built.append(interceptor)
        return tuple(built)


def build_interceptors(
    entries: Sequence["InterceptorConfig"],
    resources: Optional[InterceptorResources] = None,
    *,
    registry: Optional[InterceptorRegistry] = None,
) -> Tuple[Interceptor, ...]:
    """Build interceptors with the default registry (or a supplied one)."""
    return (registry or default_registry).build(entries, resources=resources)


default_registry = InterceptorRegistry()
default_registry.register("auth", _auth_factory)
default_registry.register("logging", _logging_factory)
default_registry.register("metrics", _metrics_factory)
default_registry.register("rate_limit", _rate_limit_factory)
default_registry.register("tracing", _tracing_factory)


__all__ = [
    "InterceptorRegistry",
    "InterceptorResources",
    "build_interceptors",
    "default_registry",
]

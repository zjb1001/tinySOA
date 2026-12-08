"""App interceptor factory delegates to the framework registry."""

from __future__ import annotations

import pytest

from app.common.interceptors import AuditInterceptor, build_interceptors
from app.main import _validate_constructible
from tinysoa.config.schema import Config
from tinysoa.core.errors import ValidationError
from tinysoa.obs.interceptors import (
    AuthInterceptor,
    LoggingInterceptor,
    MetricsInterceptor,
    TracingInterceptor,
)
from tinysoa.obs.metrics import MetricsCollector


def _config(interceptors: list[object], **observability: object) -> Config:
    return Config.from_dict(
        {
            "interceptors": interceptors,
            "observability": observability,
        }
    )


def test_build_interceptors_preserves_order_and_priorities() -> None:
    collector = MetricsCollector()
    config = _config(
        ["audit", "logging", {"type": "metrics"}, {"type": "tracing"}],
        enable_metrics=True,
        enable_tracing=True,
        tracing_endpoint="http://trace",
    )

    bundle = build_interceptors(config, collector)

    assert [type(item) for item in bundle.interceptors] == [
        AuditInterceptor,
        LoggingInterceptor,
        MetricsInterceptor,
        TracingInterceptor,
    ]
    assert [item.priority for item in bundle.interceptors] == [1, 10, 20, 15]
    assert bundle.audit is bundle.interceptors[0]
    assert bundle.metrics is bundle.interceptors[2]
    assert bundle.tracing is bundle.interceptors[3]


def test_observability_gates_skip_metrics_and_tracing() -> None:
    config = _config(
        ["audit", {"type": "metrics"}, {"type": "tracing"}],
        enable_metrics=False,
        enable_tracing=False,
    )

    bundle = build_interceptors(config, MetricsCollector())

    assert [type(item) for item in bundle.interceptors] == [AuditInterceptor]
    assert bundle.metrics is None
    assert bundle.tracing is None


def test_auth_is_now_a_framework_builtin() -> None:
    config = _config([{"type": "auth", "token": "secret"}])

    bundle = build_interceptors(config, MetricsCollector())

    assert len(bundle.interceptors) == 1
    assert isinstance(bundle.interceptors[0], AuthInterceptor)
    assert bundle.interceptors[0].priority == 5


def test_rate_limit_is_a_framework_builtin() -> None:
    config = _config([{"type": "rate_limit", "rate": 10}])

    bundle = build_interceptors(config, MetricsCollector())

    assert len(bundle.interceptors) == 1
    assert type(bundle.interceptors[0]).__name__ == "RateLimitInterceptor"
    assert bundle.interceptors[0].priority == 6


def test_unknown_type_reports_known_names() -> None:
    config = _config([{"type": "nope"}])

    with pytest.raises(ValidationError, match="known types:") as info:
        build_interceptors(config, MetricsCollector())

    message = str(info.value)
    for name in ("auth", "logging", "metrics", "rate_limit", "tracing"):
        assert name in message


def test_validate_constructible_rejects_unknown_type() -> None:
    config = _config([{"type": "nope"}])

    with pytest.raises(ValidationError, match="Unknown interceptor type"):
        _validate_constructible(config)


def test_audit_options_are_ignored() -> None:
    config = _config([{"type": "audit", "priority": 99}])

    bundle = build_interceptors(config, MetricsCollector())

    assert isinstance(bundle.interceptors[0], AuditInterceptor)
    assert bundle.interceptors[0].priority == 1


def test_priority_validation_parity() -> None:
    config = _config([{"type": "logging", "priority": True}])

    with pytest.raises(ValidationError, match="priority"):
        build_interceptors(config, MetricsCollector())

"""Framework interceptor registry and built-in factories."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tinysoa.config.schema import InterceptorConfig
from tinysoa.core.errors import DuplicateError, ValidationError
from tinysoa.core.model import Message, Method, Service
from tinysoa.obs.interceptors import (
    AuthInterceptor,
    LoggingInterceptor,
    MetricsInterceptor,
)
from tinysoa.obs.metrics import MetricsCollector
from tinysoa.runtime.interceptor_registry import (
    InterceptorRegistry,
    InterceptorResources,
    default_registry,
)
from tinysoa.spi import InterceptorChain, InvocationContext

ROOT = Path(__file__).resolve().parents[2]


def _context(token: str | None = None) -> InvocationContext:
    service = Service(name="echo", id=1, version="1.0.0", methods=[Method("say", 1)])
    headers = {} if token is None else {"Authorization": token}
    return InvocationContext(
        service=service,
        method=service.methods[0],
        request=Message(payload={"msg": "hi"}, headers=headers),
    )


def _entry(kind: str, **options: object) -> InterceptorConfig:
    return InterceptorConfig(type=kind, options=dict(options))


def test_default_registry_names() -> None:
    assert default_registry.names() == (
        "auth",
        "logging",
        "metrics",
        "rate_limit",
        "tracing",
    )


def test_build_builtins_in_declaration_order() -> None:
    built = default_registry.build(
        [
            _entry("logging"),
            _entry("metrics"),
            _entry("tracing"),
            _entry("auth", token="secret"),
        ]
    )

    assert [type(item) for item in built] == [
        LoggingInterceptor,
        MetricsInterceptor,
        type(built[2]),
        AuthInterceptor,
    ]
    assert [item.priority for item in built] == [10, 20, 15, 5]
    assert built[2].__class__.__name__ == "TracingInterceptor"


def test_rate_limit_factory_options() -> None:
    built = default_registry.build([_entry("rate_limit", rate=2.5)])
    assert type(built[0]).__name__ == "RateLimitInterceptor"
    assert built[0].priority == 6
    assert built[0].burst == 3
    assert built[0].per_method is True

    explicit = default_registry.build(
        [_entry("rate_limit", rate=5, burst=2, per_method=False, priority=4)]
    )[0]
    assert explicit.priority == 4
    assert explicit.burst == 2
    assert explicit.per_method is False

    with pytest.raises(ValidationError):
        default_registry.build([_entry("rate_limit")])
    with pytest.raises(ValidationError):
        default_registry.build([_entry("rate_limit", rate=0)])
    with pytest.raises(ValidationError):
        default_registry.build([_entry("rate_limit", rate=1, burst=0)])

    # Unknown options stay ignored for config compatibility.
    built = default_registry.build(
        [_entry("rate_limit", rate=2, algorithm="token_bucket")]
    )
    assert type(built[0]).__name__ == "RateLimitInterceptor"


def test_priority_overrides_and_validation() -> None:
    built = default_registry.build([_entry("logging", priority=3)])
    assert built[0].priority == 3

    for bad in (True, 1.5, "3"):
        with pytest.raises(ValidationError, match="priority"):
            default_registry.build([_entry("logging", priority=bad)])


def test_unknown_type_lists_known_names() -> None:
    with pytest.raises(ValidationError, match="known types:") as info:
        default_registry.build([_entry("nope")])

    message = str(info.value)
    for name in ("auth", "logging", "metrics", "rate_limit", "tracing"):
        assert name in message


def test_unknown_options_are_ignored() -> None:
    logging = default_registry.build([_entry("logging", level="DEBUG")])[0]
    tracing = default_registry.build([_entry("tracing", sample_rate=0.1)])[0]

    assert isinstance(logging, LoggingInterceptor)
    assert tracing.priority == 15


async def test_metrics_uses_injected_collector() -> None:
    collector = MetricsCollector()
    built = default_registry.build(
        [_entry("metrics")],
        resources=InterceptorResources(metrics=collector),
    )
    context = _context()
    chain = InterceptorChain(lambda ctx: _finish(ctx))
    chain.add_interceptor(built[0])

    await chain.invoke(context)

    labels = {"service": "echo", "method": "say"}
    assert collector.counter("rpc_calls_total", labels).get() == 1


async def _finish(context: InvocationContext) -> None:
    context.set_response(Message(payload={"ok": True}))


async def test_auth_token_alias_and_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    built = default_registry.build([_entry("auth", required_token="secret")])
    assert isinstance(built[0], AuthInterceptor)

    ok = _context(token="secret")
    await built[0].intercept(ok, _finish)
    assert ok.response is not None

    denied = _context(token="wrong")
    await built[0].intercept(denied, _finish)
    assert denied.error is not None
    assert str(denied.error) == "Unauthorized"

    with pytest.raises(ValidationError, match="required_token"):
        default_registry.build([_entry("auth")])


def test_registration_errors() -> None:
    registry = InterceptorRegistry()

    with pytest.raises(ValidationError, match="name"):
        registry.register("", lambda options, resources: LoggingInterceptor())

    with pytest.raises(ValidationError, match="callable"):
        registry.register("bad", object())  # type: ignore[arg-type]

    registry.register("custom", lambda options, resources: LoggingInterceptor())
    with pytest.raises(DuplicateError):
        registry.register(" CUSTOM ", lambda options, resources: LoggingInterceptor())


def test_factory_must_return_interceptor() -> None:
    registry = InterceptorRegistry()
    registry.register("bad", lambda options, resources: object())  # type: ignore[return-value]

    with pytest.raises(ValidationError, match="Interceptor"):
        registry.build([_entry("bad")])


def test_empty_build_returns_empty_tuple() -> None:
    assert default_registry.build([]) == ()


def test_registry_import_is_acyclic() -> None:
    code = (
        "from tinysoa.runtime.interceptor_registry import default_registry\n"
        "assert default_registry.names() == "
        "('auth', 'logging', 'metrics', 'rate_limit', 'tracing')\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    subprocess.run([sys.executable, "-c", code], env=env, check=True)


def test_spi_sources_do_not_import_obs() -> None:
    """Guard one-directional layering at the source level."""
    for path in (ROOT / "src/tinysoa/spi").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                modules = [] if node.module is None else [node.module]
            elif isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            else:
                continue
            for module in modules:
                assert not module.startswith("tinysoa.obs"), f"{path} imports {module}"

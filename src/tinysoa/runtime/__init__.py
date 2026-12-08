"""Runtime container, lifecycle management, and dependency resolution."""

from .container import Container
from .coordinator import DependencyCoordinator
from .dependency import DependencyResolver
from .health_monitor import HealthMonitor
from .interceptor_registry import (
    InterceptorRegistry,
    InterceptorResources,
    build_interceptors,
    default_registry,
)
from .internal_events import (
    InternalEvent,
    InternalEventDispatcher,
    InternalEventType,
    InternalSubscription,
)
from .lifecycle import (
    DefaultHealthChecker,
    HealthChecker,
    HealthCheckResult,
    HealthStatus,
    LifecycleHook,
    LifecycleManager,
)
from .local_invoker import LocalServiceInvoker
from .local_registry import LocalServiceRegistry
from .proxy import ServiceProxy, ServiceProxyConfig

__all__ = [
    "Container",
    "DefaultHealthChecker",
    "DependencyCoordinator",
    "DependencyResolver",
    "HealthChecker",
    "HealthCheckResult",
    "HealthMonitor",
    "HealthStatus",
    "InterceptorRegistry",
    "InterceptorResources",
    "InternalEvent",
    "InternalEventDispatcher",
    "InternalEventType",
    "InternalSubscription",
    "LifecycleHook",
    "LifecycleManager",
    "LocalServiceInvoker",
    "LocalServiceRegistry",
    "ServiceProxy",
    "ServiceProxyConfig",
    "build_interceptors",
    "default_registry",
]

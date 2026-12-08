"""In-process :class:`~tinysoa.api.service_api.ServiceInvoker` implementation.

The local invoker resolves a descriptor + method, checks that the service is
RUNNING, calls the bound instance method, and wraps the result in a
:class:`~tinysoa.core.model.Message`.  It deliberately does not catch business or
infrastructure exceptions: retry/timeout/breaker semantics belong to
``ServiceProxy``.
"""

from __future__ import annotations

import inspect
from typing import Any, Mapping, Optional

from tinysoa.api.service_api import MethodSelector, ServiceInvoker, ServiceSelector
from tinysoa.core.errors import NotFoundError, StateError, ValidationError
from tinysoa.core.model import Message, Method, Service, ServiceStatus

from .local_registry import LocalServiceRegistry


class LocalServiceInvoker(ServiceInvoker):
    """Dispatch ``ServiceProxy`` calls to objects in the current process."""

    def __init__(self, registry: LocalServiceRegistry) -> None:
        self._registry = registry

    async def invoke(
        self,
        service: ServiceSelector,
        method: MethodSelector,
        payload: Any | Message,
        *,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Message:
        """Resolve and call an in-process method.

        ``headers`` and ``timeout`` are accepted for contract compatibility and
        ignored: the caller's ``ServiceProxy`` owns the timeout, and local calls
        have no wire headers.  Business exceptions propagate unchanged.
        """
        del headers, timeout

        descriptor = self._resolve_service(service)
        method_model = self._resolve_method(descriptor, method)
        instance = self._registry.get_instance(descriptor.id)
        if instance is None:
            raise NotFoundError(
                f"No local instance bound for service "
                f"{descriptor.name!r} ({descriptor.id:#06x})"
            )
        if descriptor.status is not ServiceStatus.RUNNING:
            raise StateError(
                f"Service {descriptor.name!r} is {descriptor.status.value}; "
                "expected running"
            )

        handler = getattr(instance, method_model.name, None)
        if not callable(handler):
            raise NotFoundError(
                f"Service {descriptor.name!r} has no callable " f"{method_model.name!r}"
            )

        value = payload.payload if isinstance(payload, Message) else payload
        if value is None:
            result = handler()
        elif isinstance(value, Mapping):
            result = handler(**dict(value))
        else:
            result = handler(value)

        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, Message):
            return result
        return Message(payload=result)

    def _resolve_service(self, selector: ServiceSelector) -> Service:
        if isinstance(selector, Service):
            # Prefer the registered descriptor so its status is the live one.
            return self._registry.find_by_id(selector.id) or selector
        if isinstance(selector, int) and not isinstance(selector, bool):
            descriptor = self._registry.find_by_id(selector)
            if descriptor is None:
                raise NotFoundError(f"Service id {selector:#06x} is not registered")
            return descriptor
        if isinstance(selector, str):
            matches = list(self._registry.find_by_name(selector))
            if not matches:
                raise NotFoundError(f"Service {selector!r} is not registered")
            if len(matches) > 1:
                raise ValidationError(
                    f"Service name {selector!r} is ambiguous "
                    f"({len(matches)} matching services)"
                )
            return matches[0]
        raise ValidationError(f"Unsupported service selector: {selector!r}")

    @staticmethod
    def _resolve_method(service: Service, selector: MethodSelector) -> Method:
        if isinstance(selector, Method):
            for method in service.methods:
                if method.id == selector.id and method.name == selector.name:
                    return method
            raise NotFoundError(
                f"Method {selector.name!r} does not belong to "
                f"service {service.name!r}"
            )
        if isinstance(selector, str):
            for method in service.methods:
                if method.name == selector:
                    return method
        elif isinstance(selector, int) and not isinstance(selector, bool):
            for method in service.methods:
                if method.id == selector:
                    return method
        raise NotFoundError(
            f"Method {selector!r} not found in service {service.name!r}"
        )

"""In-process ``ServiceInvoker`` used by the demo's ServiceProxy clients.

tinySOA ships invokers for transport stacks (SOME/IP methods) but no production
in-process invoker.  Single-process applications and tests therefore need this
small adapter before they can use ServiceProxy.  It is kept deliberately thin:
resolve a descriptor + method, call the bound async method, wrap the result in a
``Message``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, Optional

from tinysoa.api.service_api import MethodSelector, ServiceInvoker, ServiceSelector
from tinysoa.core.errors import NotFoundError, ValidationError
from tinysoa.core.model import Message, Method, Service
from tinysoa.runtime.container import Container


class LocalServiceInvoker(ServiceInvoker):
    """Dispatch method calls to service instances in the same process."""

    def __init__(self, container: Container) -> None:
        self._container = container
        self._instances: Dict[int, Any] = {}

    def bind(self, service_id: int, instance: Any) -> None:
        """Associate a service id with the object that implements it."""
        self._instances[service_id] = instance

    async def invoke(
        self,
        service: ServiceSelector,
        method: MethodSelector,
        payload: Any | Message,
        *,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Message:
        """Resolve and call an in-process async method.

        ``headers`` and ``timeout`` are accepted for contract compatibility and
        ignored here: the injected ServiceProxy enforces the timeout, and a local
        call has no wire headers to inspect.
        """
        del headers, timeout

        descriptor = self._resolve_service(service)
        method_model = self._resolve_method(descriptor, method)
        instance = self._instances.get(descriptor.id)
        if instance is None:
            raise NotFoundError(
                f"no local instance registered for service "
                f"{descriptor.name!r} ({descriptor.id:#06x})"
            )

        handler = getattr(instance, method_model.name, None)
        if not callable(handler):
            raise NotFoundError(
                f"service {descriptor.name!r} has no callable " f"{method_model.name!r}"
            )

        value = payload.payload if isinstance(payload, Message) else payload
        if value is None:
            result = await handler()
        elif isinstance(value, Mapping):
            result = await handler(**dict(value))
        else:
            result = await handler(value)
        return Message(payload=result)

    def _resolve_service(self, selector: ServiceSelector) -> Service:
        if isinstance(selector, Service):
            return selector
        if isinstance(selector, int) and not isinstance(selector, bool):
            descriptor = self._container.get_service(selector)
            if descriptor is None:
                raise NotFoundError(f"service id {selector:#06x} is not registered")
            return descriptor
        if isinstance(selector, str):
            matches = self._container.find_by_name(selector)
            if not matches:
                raise NotFoundError(f"service {selector!r} is not registered")
            if len(matches) > 1:
                raise ValidationError(
                    f"service name {selector!r} is ambiguous ({len(matches)} matches)"
                )
            return matches[0]
        raise ValidationError(f"unsupported service selector: {selector!r}")

    @staticmethod
    def _resolve_method(service: Service, selector: MethodSelector) -> Method:
        if isinstance(selector, Method):
            return selector
        if isinstance(selector, str):
            for method in service.methods:
                if method.name == selector:
                    return method
        elif isinstance(selector, int) and not isinstance(selector, bool):
            for method in service.methods:
                if method.id == selector:
                    return method
        raise NotFoundError(
            f"method {selector!r} not found in service {service.name!r}"
        )

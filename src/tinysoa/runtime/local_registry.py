"""In-process service registry used by the local execution path.

This is a deliberately small :class:`~tinysoa.api.service_api.ServiceRegistry`
implementation: it keeps service descriptors and the object that implements
them in the same process.  It is single-event-loop oriented and does not do
discovery, leasing, or network I/O.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, Mapping, Optional, Set

from tinysoa.api.service_api import ServiceRegistry
from tinysoa.core.errors import DuplicateError
from tinysoa.core.model import Service


class LocalServiceRegistry(ServiceRegistry):
    """Registry of service descriptors plus their in-process instances.

    ``register`` follows the ABC and only stores a descriptor.  ``bind`` stores
    the descriptor and the implementing instance; ``LocalServiceInvoker``
    resolves the instance from here.  Registering the same descriptor object
    more than once is idempotent; a different descriptor with the same id is a
    duplicate.
    """

    def __init__(self) -> None:
        self._services: Dict[int, Service] = {}
        self._instances: Dict[int, Any] = {}
        self._name_index: Dict[str, Set[int]] = {}

    @classmethod
    def from_instances(
        cls,
        services: Iterable[Service],
        instances: Mapping[int, Any],
    ) -> "LocalServiceRegistry":
        """Build a registry from descriptors and an ``id -> instance`` map.

        Descriptors without a matching instance are left unregistered so an
        invocation fails explicitly with ``NotFoundError`` instead of silently
        calling a stale object.
        """
        registry = cls()
        for service in services:
            instance = instances.get(service.id)
            if instance is not None:
                registry.bind(service, instance)
        return registry

    def register(self, service: Service) -> None:
        """Register a descriptor, keeping the same-object case idempotent."""
        existing = self._services.get(service.id)
        if existing is not None and existing is not service:
            raise DuplicateError(
                f"Service id {service.id:#06x} is already registered by "
                f"{existing.name!r}"
            )
        if existing is service:
            return
        self._services[service.id] = service
        self._name_index.setdefault(service.name, set()).add(service.id)

    def bind(self, service: Service, instance: Any) -> None:
        """Register ``service`` and associate ``instance`` with it."""
        self.register(service)
        self._instances[service.id] = instance

    def deregister(self, service_id: int) -> None:
        """Remove the descriptor and instance; safe when already absent."""
        service = self._services.pop(service_id, None)
        self._instances.pop(service_id, None)
        if service is None:
            return
        ids = self._name_index.get(service.name)
        if ids is None:
            return
        ids.discard(service_id)
        if not ids:
            self._name_index.pop(service.name, None)

    def find_by_id(self, service_id: int) -> Optional[Service]:
        return self._services.get(service_id)

    def find_by_name(self, name: str) -> Iterable[Service]:
        return [
            self._services[service_id]
            for service_id in self._name_index.get(name, set())
            if service_id in self._services
        ]

    def list_services(self) -> Iterable[Service]:
        return list(self._services.values())

    def get_instance(self, service_id: int) -> Optional[Any]:
        """Return the bound implementation, or ``None``."""
        return self._instances.get(service_id)

    def clear(self) -> None:
        """Drop all descriptors and instances (test/teardown helper)."""
        self._services.clear()
        self._instances.clear()
        self._name_index.clear()

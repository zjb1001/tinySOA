from __future__ import annotations

from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    Iterable,
    Mapping,
    Optional,
)

from tinysoa.api.service_api import MethodSelector
from tinysoa.core.errors import NotFoundError, StateError
from tinysoa.core.model import Message

from .bus import EventHandler, TopicPublisher, TopicSubscriber
from .someip import SomeIPEndpoint, SomeIPEventBus, SomeIPTopicMapping
from .someip_method import (
    MethodHandler,
    SomeIPMethodDispatcher,
    SomeIPMethodInvoker,
    SomeIPServiceBinding,
)


async def _noop_notification(*_args: Any) -> None:
    """Default eventgroup notification callback for publishers."""
    return None


class SomeIPService:
    """Application-facing SOME/IP service facade.

    Owns one endpoint and exposes three application views:

    - ``publisher(topic)`` / ``subscriber(topic)`` for events
    - ``method(name)`` for server-side method handlers
    - ``invoke(method, payload)`` for client-side RPC

    The event bus and method dispatcher share the same endpoint and
    ``SomeIPServiceInstance``, so one service has one SD Offer and one port.
    """

    def __init__(
        self,
        binding: SomeIPServiceBinding,
        *,
        event_mappings: Optional[Mapping[str, SomeIPTopicMapping]] = None,
        local_ip: Optional[str] = None,
        is_publisher: bool = True,
        endpoint: Optional[SomeIPEndpoint] = None,
    ):
        self.binding = binding
        self.local_ip = binding.local_ip if local_ip is None else local_ip
        self.is_publisher = is_publisher
        self._owns_endpoint = endpoint is None
        self._endpoint = endpoint or SomeIPEndpoint(
            local_ip=self.local_ip,
            publisher_port=binding.server_port,
            is_publisher=is_publisher,
            mappings=(event_mappings or {}).values(),
        )
        self._event_bus: Optional[SomeIPEventBus] = None
        if event_mappings:
            self._event_bus = SomeIPEventBus(
                dict(event_mappings),
                local_ip=self.local_ip,
                publisher_port=binding.server_port,
                is_publisher=is_publisher,
                endpoint=self._endpoint,
            )
        self._dispatcher = SomeIPMethodDispatcher(
            binding,
            local_ip=self.local_ip,
            server_port=binding.server_port,
            endpoint=self._endpoint,
        )
        self._invoker: Optional[SomeIPMethodInvoker] = None
        self._publishers: Dict[str, TopicPublisher] = {}
        self._registered_eventgroups: set[int] = set()
        self._eventgroup_intervals: Dict[int, Optional[float]] = {}
        self._subscriptions: Dict[int, Callable[..., Any]] = {}
        self._started = False

    @property
    def endpoint(self) -> SomeIPEndpoint:
        return self._endpoint

    @property
    def event_bus(self) -> Optional[SomeIPEventBus]:
        return self._event_bus

    @property
    def dispatcher(self) -> SomeIPMethodDispatcher:
        return self._dispatcher

    @property
    def sd_protocol(self):
        """The SOME/IP Service Discovery protocol, or ``None`` when unavailable."""
        return self._endpoint.sd_protocol

    @property
    def is_started(self) -> bool:
        return self._started

    def publisher(self, topic: str) -> TopicPublisher:
        """Return (and remember) an event publisher for ``topic``."""
        if self._event_bus is None:
            raise StateError("SomeIPService has no event mappings")
        if topic not in self._event_bus.mappings:
            raise NotFoundError(f"No event mapping for topic: {topic}")
        publisher = self._publishers.get(topic)
        if publisher is None:
            publisher = TopicPublisher(self._event_bus, topic)
            self._publishers[topic] = publisher
        return publisher

    def subscriber(self, topic: str, handler: EventHandler) -> TopicSubscriber:
        """Return an event subscriber for ``topic`` and ``handler``."""
        if self._event_bus is None:
            raise StateError("SomeIPService has no event mappings")
        if topic not in self._event_bus.mappings:
            raise NotFoundError(f"No event mapping for topic: {topic}")
        return TopicSubscriber(self._event_bus, topic, handler)

    def method(self, name: str) -> Callable[[MethodHandler], MethodHandler]:
        """Decorator registering a server-side async method handler."""
        return self._dispatcher.method(name)

    def register_method(self, name: str, handler: MethodHandler) -> None:
        """Register a server-side async method handler."""
        self._dispatcher.register(name, handler)

    def register_eventgroup(
        self,
        eventgroup_id: int,
        on_notification: Optional[Callable[..., Awaitable[None]]] = None,
        *,
        interval: Optional[float] = 0.5,
    ) -> None:
        """Declare an eventgroup on this service before ``start``.

        Registration is queued on the shared service instance so the group is
        part of the first SD Offer (publisher mode).
        """
        if self._event_bus is not None:
            raise StateError("eventgroups and topic event_mappings cannot be combined")
        instance = self._endpoint.get_or_create_service_instance(
            self.binding.service_id,
            self.binding.instance_id,
            self.binding.major_version,
            port=self.binding.server_port or None,
        )
        instance.add_eventgroup(
            eventgroup_id,
            on_notification or _noop_notification,
            interval=interval,
        )
        self._registered_eventgroups.add(eventgroup_id)
        self._eventgroup_intervals[eventgroup_id] = interval

    async def notify_events(
        self,
        eventgroup_id: int,
        values: Mapping[int, bytes],
        *,
        events: Optional[Iterable[int]] = None,
    ) -> None:
        """Publish raw event values through a declared eventgroup."""
        if not self._started:
            raise StateError("SomeIPService is not started")
        if not self.is_publisher:
            raise StateError("SomeIPService is not a publisher")
        # Only pre-registered groups may request cyclic notification; a raw
        # notify on an undeclared group stays one-shot.
        interval = (
            self._eventgroup_intervals[eventgroup_id]
            if eventgroup_id in self._eventgroup_intervals
            else None
        )
        publisher = await self._endpoint.get_or_create_publisher(
            service_id=self.binding.service_id,
            instance_id=self.binding.instance_id,
            major_version=self.binding.major_version,
            eventgroup_id=eventgroup_id,
            on_notification=_noop_notification,
            interval=interval,
        )
        self._registered_eventgroups.add(eventgroup_id)
        await publisher.notify_events(eventgroup_id, values, events=events)

    async def notify(self, eventgroup_id: int, event_id: int, payload: bytes) -> None:
        """Publish one raw event value."""
        await self.notify_events(eventgroup_id, {event_id: payload}, events=[event_id])

    async def subscribe_eventgroup(
        self,
        eventgroup_id: int,
        handler: Callable[[int, bytes], Awaitable[None]],
    ) -> None:
        """Subscribe to a remote eventgroup; handler receives (event_id, payload)."""
        if not self._started:
            raise StateError("SomeIPService is not started")
        if eventgroup_id in self._subscriptions:
            raise StateError(f"Eventgroup {eventgroup_id:#x} is already subscribed")
        await self._endpoint.subscribe(
            service_id=self.binding.service_id,
            instance_id=self.binding.instance_id,
            eventgroup_id=eventgroup_id,
            major_version=self.binding.major_version,
            on_notification=handler,
            include_event_id=True,
        )
        self._subscriptions[eventgroup_id] = handler

    async def unsubscribe_eventgroup(self, eventgroup_id: int) -> None:
        """Stop a remote eventgroup subscription."""
        self._subscriptions.pop(eventgroup_id, None)
        await self._endpoint.unsubscribe(
            service_id=self.binding.service_id,
            instance_id=self.binding.instance_id,
            eventgroup_id=eventgroup_id,
        )

    async def register(self, participant: object) -> None:
        """Register an event publisher or subscriber with the service bus."""
        if not self._started:
            raise StateError("SomeIPService is not started")
        if self._event_bus is None:
            raise StateError("SomeIPService has no event mappings")
        await self._event_bus.register(participant)

    async def unregister(self, participant: object) -> None:
        """Unregister an event publisher or subscriber from the service bus."""
        if self._event_bus is None:
            raise StateError("SomeIPService has no event mappings")
        await self._event_bus.unregister(participant)

    async def start(self) -> None:
        """Start the shared endpoint, event bus, methods, and eventgroups."""
        if self._started:
            return
        try:
            if not self._endpoint.started:
                await self._endpoint.start()
            if self._event_bus is not None:
                await self._event_bus.start()
            if self._dispatcher.has_handlers:
                await self._dispatcher.start()
            if self.is_publisher:
                for eventgroup_id in sorted(self._registered_eventgroups):
                    await self._endpoint.get_or_create_publisher(
                        service_id=self.binding.service_id,
                        instance_id=self.binding.instance_id,
                        major_version=self.binding.major_version,
                        eventgroup_id=eventgroup_id,
                        on_notification=_noop_notification,
                        interval=self._eventgroup_intervals.get(eventgroup_id, 0.5),
                    )
            self._started = True
        except BaseException:
            await self._shutdown(raise_errors=False)
            raise

    async def stop(self) -> None:
        """Stop RPC client, methods, events, and the owned endpoint."""
        if not self._started and not (self._owns_endpoint and self._endpoint.started):
            return
        await self._shutdown(raise_errors=True)

    async def _shutdown(self, *, raise_errors: bool) -> None:
        """Best-effort teardown that also works after a partial ``start``."""
        self._started = False
        errors: list[BaseException] = []

        if self._invoker is not None:
            try:
                await self._invoker.stop()
            except BaseException as exc:
                errors.append(exc)
            self._invoker = None

        for eventgroup_id in list(self._subscriptions):
            try:
                await self._endpoint.unsubscribe(
                    service_id=self.binding.service_id,
                    instance_id=self.binding.instance_id,
                    eventgroup_id=eventgroup_id,
                )
            except BaseException as exc:
                errors.append(exc)
        self._subscriptions.clear()

        try:
            await self._dispatcher.stop()
        except BaseException as exc:
            errors.append(exc)
        if self._event_bus is not None:
            try:
                await self._event_bus.stop()
            except BaseException as exc:
                errors.append(exc)
        if self._owns_endpoint and self._endpoint.started:
            try:
                await self._endpoint.stop()
            except BaseException as exc:
                errors.append(exc)

        self._registered_eventgroups.clear()
        self._eventgroup_intervals.clear()

        if errors and raise_errors:
            first = errors[0]
            if len(errors) > 1:
                raise first from errors[1]
            raise first

    async def invoke(
        self,
        method: MethodSelector,
        payload: Any,
        *,
        headers: Optional[Mapping[str, str]] = None,
        timeout: Optional[float] = None,
    ) -> Message:
        """Invoke a remote method through the shared endpoint."""
        if not self._started:
            raise StateError("SomeIPService is not started")
        if not self.binding.methods:
            raise NotFoundError("SomeIPService binding has no methods")
        if self._invoker is None:
            self._invoker = SomeIPMethodInvoker(
                self.binding,
                local_ip=self.local_ip,
                local_port=self.binding.local_port,
                endpoint=self._endpoint,
            )
            await self._invoker.start()
        return await self._invoker.invoke(
            self.binding.name,
            method,
            payload,
            headers=headers,
            timeout=timeout,
        )

"""Declarative service definition API.

The decorators build the same :class:`~tinysoa.core.model.Service` descriptor
used by the imperative API, so they are additive: ``Container``,
``LifecycleManager`` and the protocol stacks do not need to know whether a
service was declared with ``@Service`` or constructed by hand.

Scope:

- ``@Service`` binds service metadata and discovers ``@rpc`` methods;
- ``@rpc`` marks an async method with a SOME/IP-style method id;
- ``eventgroup(...)`` declares a SOME/IP eventgroup (and its events) on the
  class; instance access returns a ``BoundEventGroup`` with ``values`` and
  ``notify_once()``;
- ``register()`` / ``start()`` / ``stop()`` are generated on the class and
  reuse ``Container`` and, when available, ``LifecycleManager``;
- ``start(bind=...)`` attaches the service to SOME/IP through ``SomeIPService``
  (publisher by default, or subscriber with ``is_publisher=False``).

The SOME/IP imports stay lazy so ``tinysoa`` remains importable without the
vendored ``someip`` package.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
import socket
import weakref
from collections.abc import MutableMapping
from contextlib import suppress
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    Optional,
    Protocol,
    Set,
    Tuple,
    Union,
)

from tinysoa.core.errors import DuplicateError, StateError, ValidationError
from tinysoa.core.model import (
    Endpoint,
    Event,
    Method,
    ServiceDependency,
    ServiceStatus,
)
from tinysoa.core.model import Service as ServiceModel
from tinysoa.runtime.container import Container
from tinysoa.runtime.lifecycle import LifecycleManager

Version = Union[str, Tuple[int, int]]

_SERVICE_ATTR = "_tinysoa_service"
_RPC_ATTR = "_tinysoa_rpc"
_RESERVED_NAMES = (
    "service_descriptor",
    "service_metadata",
    "register",
    "start",
    "stop",
    "reset",
)

_EVENT_ID_MAX = 0x7FFE
_EVENTGROUP_ID_MAX = 0xFFFF

logger = logging.getLogger(__name__)


def _validate_range(name: str, value: int, minimum: int, maximum: int) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        raise ValidationError(
            f"{name} must be an int in {minimum}..{maximum}, got {value!r}"
        )


def _validate_event_id(event_id: int, field_name: str = "event_id") -> None:
    _validate_range(field_name, event_id, 0, _EVENT_ID_MAX)


def _validate_eventgroup_id(eventgroup_id: int) -> None:
    _validate_range("eventgroup_id", eventgroup_id, 0, _EVENTGROUP_ID_MAX)


class _SomeIPTransport(Protocol):
    """Minimal transport surface the declarative layer relies on."""

    @property
    def sd_protocol(self) -> Any: ...

    @property
    def is_started(self) -> bool: ...

    async def start(self) -> None: ...

    async def stop(self) -> None: ...

    def register_method(self, name: str, handler: Callable[..., Any]) -> None: ...

    def register_eventgroup(
        self, eventgroup_id: int, *, interval: Optional[float] = None
    ) -> None: ...

    async def notify_events(
        self,
        eventgroup_id: int,
        values: Mapping[int, bytes],
        *,
        events: Optional[Iterable[int]] = None,
    ) -> None: ...

    async def subscribe_eventgroup(
        self, eventgroup_id: int, handler: Callable[..., Any]
    ) -> None: ...

    async def unsubscribe_eventgroup(self, eventgroup_id: int) -> None: ...


@dataclass(frozen=True)
class SomeIPBind:
    """SOME/IP transport settings for ``@Service.start(bind=...)``.

    ``instance_id`` defaults to the value declared on ``@Service`` (or 0);
    ``major_version`` / ``minor_version`` default to the descriptor version.
    ``port`` is the publisher's unicast port; 0 lets the framework pick an
    ephemeral port.  Subscribers ignore ``port`` for the notification socket.
    """

    instance_id: Optional[int] = None
    local_ip: str = "127.0.0.1"
    port: int = 0
    major_version: Optional[int] = None
    minor_version: Optional[int] = None
    is_publisher: bool = True
    timeout: float = 5.0
    discovery_timeout: float = 10.0

    def __post_init__(self) -> None:
        if self.instance_id is not None:
            _validate_range("instance_id", self.instance_id, 0, 0xFFFF)
        if not isinstance(self.local_ip, str) or not self.local_ip:
            raise ValidationError("SomeIPBind.local_ip must be a non-empty string")
        _validate_range("port", self.port, 0, 0xFFFF)
        if self.major_version is not None:
            _validate_range("major_version", self.major_version, 0, 0xFF)
        if self.minor_version is not None:
            _validate_range("minor_version", self.minor_version, 0, 0xFFFFFFFF)
        if not isinstance(self.is_publisher, bool):
            raise ValidationError("SomeIPBind.is_publisher must be a boolean")
        for name in ("timeout", "discovery_timeout"):
            value = getattr(self, name)
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0
            ):
                raise ValidationError(
                    f"SomeIPBind.{name} must be a positive finite number"
                )


class EventGroup:
    """Declarative SOME/IP eventgroup assigned to a class attribute.

    Accessing the attribute on the class returns the declaration; accessing it
    on an instance returns a cached :class:`BoundEventGroup`.
    """

    def __init__(self, *, id: int, events: Iterable[Event] = ()) -> None:
        _validate_eventgroup_id(id)
        event_tuple = tuple(events)
        if not event_tuple:
            raise ValidationError("eventgroup requires at least one Event")
        for event in event_tuple:
            if not isinstance(event, Event):
                raise ValidationError("eventgroup events must be Event instances")
            _validate_event_id(event.id)
        names = [event.name for event in event_tuple]
        if len(names) != len(set(names)):
            raise DuplicateError("eventgroup event names must be unique")
        ids = [event.id for event in event_tuple]
        if len(ids) != len(set(ids)):
            raise DuplicateError("eventgroup event ids must be unique")
        self.id = id
        self.events = event_tuple
        self._name: Optional[str] = None

    def __set_name__(self, owner: type, name: str) -> None:
        if self._name is not None and self._name != name:
            raise ValidationError(
                f"eventgroup {self.id:#06x} is assigned to multiple attributes: "
                f"{self._name!r} and {name!r}"
            )
        self._name = name

    def __get__(self, instance: Any, owner: Optional[type] = None) -> Any:
        if instance is None:
            return self
        metadata = _metadata(type(instance))
        name = self._name or f"eventgroup_{self.id:04x}"
        handle = metadata.bound_eventgroups.get(name)
        if handle is None:
            handle = BoundEventGroup(metadata, self)
            metadata.bound_eventgroups[name] = handle
        return handle

    def __repr__(self) -> str:
        return f"EventGroup(id={self.id:#06x}, events={self.events!r})"


def eventgroup(*, id: int, events: Iterable[Event] = ()) -> EventGroup:
    """Declare a SOME/IP eventgroup with optional event descriptors."""
    return EventGroup(id=id, events=events)


class EventGroupValues(MutableMapping[int, bytes]):
    """Validated ``event_id -> bytes`` mapping exposed as ``group.values``."""

    def __init__(self, group: EventGroup) -> None:
        self._group = group
        self._data: Dict[int, bytes] = {}

    def _declared_ids(self) -> set[int]:
        return {event.id for event in self._group.events}

    def _validate(self, event_id: int, payload: bytes) -> bytes:
        _validate_event_id(event_id)
        declared = self._declared_ids()
        if declared and event_id not in declared:
            raise ValidationError(
                f"event id {event_id:#06x} is not declared in eventgroup "
                f"{self._group.id:#06x}"
            )
        if not isinstance(payload, (bytes, bytearray)):
            raise ValidationError("event payload must be bytes")
        return bytes(payload)

    def __getitem__(self, event_id: int) -> bytes:
        return self._data[event_id]

    def __setitem__(self, event_id: int, payload: bytes) -> None:
        self._data[event_id] = self._validate(event_id, payload)

    def __delitem__(self, event_id: int) -> None:
        del self._data[event_id]

    def __iter__(self):
        return iter(self._data)

    def __len__(self) -> int:
        return len(self._data)

    def snapshot(self) -> Dict[int, bytes]:
        """Return a shallow copy of the validated values."""
        return dict(self._data)


class BoundEventGroup:
    """Instance-level view of an :class:`EventGroup`."""

    def __init__(self, metadata: DeclarativeServiceMetadata, group: EventGroup) -> None:
        self._metadata = metadata
        self._group = group
        self.values = EventGroupValues(group)

    @property
    def id(self) -> int:
        return self._group.id

    @property
    def events(self) -> Tuple[Event, ...]:
        return self._group.events

    def _declared_ids(self) -> set[int]:
        return self.values._declared_ids()

    def __setitem__(self, event_id: int, payload: bytes) -> None:
        self.values[event_id] = payload

    def __getitem__(self, event_id: int) -> bytes:
        return self.values[event_id]

    async def notify_once(self, events: Optional[Iterable[int]] = None) -> None:
        """Publish the stored values for ``events`` (default: all values)."""
        transport = self._metadata.transport
        if transport is None:
            raise StateError("service is not bound to a SOME/IP transport")
        event_ids = list(self.values) if events is None else list(events)
        if not event_ids:
            return
        declared = self._declared_ids()
        for event_id in event_ids:
            _validate_event_id(event_id)
            if declared and event_id not in declared:
                raise ValidationError(
                    f"event id {event_id:#06x} is not declared in eventgroup "
                    f"{self._group.id:#06x}"
                )
            if event_id not in self.values:
                raise ValidationError(
                    f"no value has been set for event id {event_id:#06x}"
                )
        selected = {event_id: self.values[event_id] for event_id in event_ids}
        await transport.notify_events(self._group.id, selected, events=event_ids)

    def __repr__(self) -> str:
        return (
            f"BoundEventGroup(id={self._group.id:#06x}, "
            f"values={sorted(self.values)})"
        )


@dataclass(frozen=True)
class RpcMetadata:
    """Metadata attached to a method by :func:`rpc`."""

    method_id: int
    input_schema: Optional[Dict[str, Any]] = None
    output_schema: Optional[Dict[str, Any]] = None
    idempotent: bool = False


class _LoopBoundLock:
    """An ``asyncio.Lock`` per running event loop.

    Declarative metadata is class-level, but an ``asyncio.Lock`` binds to the
    first loop that uses it.  Creating a fresh lock for each loop keeps the
    same class usable from multiple test loops/runtimes without leaking a stale
    loop binding.
    """

    def __init__(self) -> None:
        self._locks: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Lock
        ] = weakref.WeakKeyDictionary()

    def _lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock

    def locked(self) -> bool:
        return self._lock().locked()

    async def __aenter__(self) -> "_LoopBoundLock":
        await self._lock().acquire()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        self._lock().release()


@dataclass
class DeclarativeServiceMetadata:
    """Runtime metadata generated by :func:`service` for a decorated class."""

    service: ServiceModel
    implementation: type
    instance_id: Optional[int] = None
    rpc_methods: Mapping[str, Method] = field(default_factory=dict)
    instance: Any = field(default=None, repr=False)
    lifecycle: Optional[LifecycleManager] = field(default=None, repr=False)
    lifecycle_lock: _LoopBoundLock = field(default_factory=_LoopBoundLock, repr=False)
    lock_owner: Optional[asyncio.Task[Any]] = field(default=None, repr=False)
    eventgroups: Mapping[str, EventGroup] = field(default_factory=dict)
    bind: Optional[SomeIPBind] = field(default=None, repr=False)
    transport: Optional[_SomeIPTransport] = field(default=None, repr=False)
    bound_eventgroups: Dict[str, BoundEventGroup] = field(
        default_factory=dict, repr=False
    )
    unbind_lock: _LoopBoundLock = field(default_factory=_LoopBoundLock, repr=False)
    hooked_lifecycles: Set[int] = field(default_factory=set, repr=False)
    cleanup_tasks: Set[asyncio.Task[Any]] = field(default_factory=set, repr=False)


def _normalize_version(version: Version) -> str:
    if isinstance(version, tuple):
        if len(version) != 2 or any(
            isinstance(part, bool) or not isinstance(part, int) or part < 0
            for part in version
        ):
            raise ValidationError(
                "version tuple must be (major, minor) with non-negative ints"
            )
        return f"{version[0]}.{version[1]}"
    if not isinstance(version, str) or not version:
        raise ValidationError("version must be a non-empty string or (major, minor)")
    return version


def _validate_id(value: int, field_name: str) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValidationError(f"{field_name} must be an int >= 0")


def rpc(
    *,
    method_id: int,
    input_schema: Optional[Dict[str, Any]] = None,
    output_schema: Optional[Dict[str, Any]] = None,
    idempotent: bool = False,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Mark an async method as a service method.

    The method name becomes ``Method.name`` and ``method_id`` becomes
    ``Method.id``.  ``idempotent=True`` marks the method as safe for retry
    policies; the default is conservative.  Only async instance methods are
    supported in this cut.
    """
    _validate_id(method_id, "method_id")
    if not isinstance(idempotent, bool):
        raise ValidationError("idempotent must be a boolean")

    def decorate(func: Callable[..., Any]) -> Callable[..., Any]:
        if not inspect.iscoroutinefunction(func):
            raise ValidationError("@rpc methods must be async functions")
        if hasattr(func, _RPC_ATTR):
            raise ValidationError("method is already decorated with @rpc")
        setattr(
            func,
            _RPC_ATTR,
            RpcMetadata(
                method_id=method_id,
                input_schema=input_schema,
                output_schema=output_schema,
                idempotent=idempotent,
            ),
        )
        return func

    return decorate


def _collect_rpc_methods(cls: type) -> list[Method]:
    """Collect ``@rpc`` methods across the MRO (subclass overrides win)."""
    methods_by_name: Dict[str, Method] = {}
    for base in reversed(cls.__mro__):
        if base is object:
            continue
        for name, attribute in base.__dict__.items():
            metadata = getattr(attribute, _RPC_ATTR, None)
            if metadata is None:
                continue
            methods_by_name[name] = Method(
                name=name,
                id=metadata.method_id,
                input_schema=metadata.input_schema,
                output_schema=metadata.output_schema,
                idempotent=metadata.idempotent,
            )
    return list(methods_by_name.values())


def _collect_eventgroups(cls: type) -> Dict[str, EventGroup]:
    """Collect eventgroup declarations across the MRO (subclass wins).

    A subclass attribute that is not an ``EventGroup`` removes an inherited
    group (tombstone semantics).
    """
    groups: Dict[str, EventGroup] = {}
    for base in reversed(cls.__mro__):
        if base is object:
            continue
        for name, attribute in base.__dict__.items():
            if isinstance(attribute, EventGroup):
                groups[name] = attribute
            elif name in groups:
                del groups[name]
    ids = [group.id for group in groups.values()]
    if len(ids) != len(set(ids)):
        raise DuplicateError("Eventgroup ids must be unique within a service")
    return groups


def _merge_events(
    declared: Iterable[Event], groups: Mapping[str, EventGroup]
) -> List[Event]:
    """Merge explicit service events with events declared inside eventgroups."""
    merged = list(declared)
    for group in groups.values():
        merged.extend(group.events)
    return merged


def _parse_someip_version(version: str) -> Tuple[int, int]:
    parts = version.split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
    except (IndexError, ValueError) as exc:
        raise ValidationError(
            f"cannot derive SOME/IP version from {version!r}"
        ) from exc
    return major, minor


def _allocate_udp_port(local_ip: str) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((local_ip, 0))
        return int(sock.getsockname()[1])


def _metadata(cls: type) -> DeclarativeServiceMetadata:
    metadata = cls.__dict__.get(_SERVICE_ATTR)
    if not isinstance(metadata, DeclarativeServiceMetadata):
        raise StateError(f"{cls.__name__} is not decorated with @Service")
    return metadata


def _service_descriptor(cls: type) -> ServiceModel:
    """Return the :class:`Service` descriptor built by :func:`service`."""
    return _metadata(cls).service


def _service_metadata(cls: type) -> DeclarativeServiceMetadata:
    """Return the declarative metadata (instance slot, hooks, lifecycle)."""
    return _metadata(cls)


def _register(cls: type, container: Container) -> ServiceModel:
    """Register the descriptor in ``container`` (idempotent for this class)."""
    descriptor = _service_descriptor(cls)
    existing = container.get_service(descriptor.id)
    if existing is descriptor:
        return descriptor
    container.add_service(descriptor)
    return descriptor


def _reject_reentrant(metadata: DeclarativeServiceMetadata) -> None:
    current = asyncio.current_task()
    if metadata.lifecycle_lock.locked() and metadata.lock_owner is current:
        raise StateError("reentrant start/stop is not supported")


def _accepts_event_handler_args(handler: Callable[..., Any]) -> bool:
    """Return whether ``handler`` can be called as ``(event_id, payload)``."""
    try:
        signature = inspect.signature(handler)
    except (TypeError, ValueError):
        return True
    try:
        signature.bind(0, b"")
    except TypeError:
        return False
    return True


def _normalize_bind(
    bind: Any, metadata: DeclarativeServiceMetadata
) -> Optional[SomeIPBind]:
    """Normalize a bind argument into a fully resolved :class:`SomeIPBind`."""
    if bind is None:
        return None
    if isinstance(bind, SomeIPBind):
        resolved = bind
    elif isinstance(bind, (tuple, list)):
        if len(bind) != 2:
            raise ValidationError("bind must be (host, port) or SomeIPBind")
        host, port = bind
        if not isinstance(host, str) or not host:
            raise ValidationError("bind host must be a non-empty string")
        _validate_range("bind port", port, 0, 0xFFFF)
        resolved = SomeIPBind(local_ip=host, port=port)
    else:
        raise ValidationError("bind must be a SomeIPBind, (host, port), or None")

    instance_id = resolved.instance_id
    if instance_id is None:
        instance_id = metadata.instance_id or 0

    major_version = resolved.major_version
    minor_version = resolved.minor_version
    if major_version is None or minor_version is None:
        parsed_major, parsed_minor = _parse_someip_version(metadata.service.version)
        if major_version is None:
            major_version = parsed_major
        if minor_version is None:
            minor_version = parsed_minor

    port = resolved.port
    if resolved.is_publisher and port == 0:
        try:
            port = _allocate_udp_port(resolved.local_ip)
        except OSError as exc:
            raise ValidationError(
                f"cannot allocate a local port on {resolved.local_ip!r}: {exc}"
            ) from exc

    return SomeIPBind(
        instance_id=instance_id,
        local_ip=resolved.local_ip,
        port=port,
        major_version=major_version,
        minor_version=minor_version,
        is_publisher=resolved.is_publisher,
        timeout=resolved.timeout,
        discovery_timeout=resolved.discovery_timeout,
    )


def _build_transport(
    metadata: DeclarativeServiceMetadata, bind: SomeIPBind
) -> _SomeIPTransport:
    """Build a ``SomeIPService`` for a resolved bind (lazy someip import)."""
    from tinysoa.eventbus.someip_method import SomeIPServiceBinding
    from tinysoa.eventbus.someip_service import SomeIPService

    descriptor = metadata.service
    methods = {method.name: method.id for method in descriptor.methods}
    port = bind.port

    instance_id = bind.instance_id if bind.instance_id is not None else 0
    major_version = bind.major_version if bind.major_version is not None else 1
    minor_version = bind.minor_version if bind.minor_version is not None else 0

    binding = SomeIPServiceBinding(
        name=descriptor.name,
        service_id=descriptor.id,
        instance_id=instance_id,
        methods=methods,
        major_version=major_version,
        minor_version=minor_version,
        local_ip=bind.local_ip,
        local_port=0 if bind.is_publisher else port,
        server_port=port if bind.is_publisher else 0,
        timeout=bind.timeout,
        discovery_timeout=bind.discovery_timeout,
    )
    return SomeIPService(
        binding, local_ip=bind.local_ip, is_publisher=bind.is_publisher
    )


async def _bind_transport(
    metadata: DeclarativeServiceMetadata, instance: Any, bind: Any
) -> None:
    """Attach the service to SOME/IP, validating subscriber handlers first."""
    resolved = _normalize_bind(bind, metadata)
    if resolved is None:
        return
    if metadata.transport is not None:
        if not metadata.transport.is_started:
            # The retained transport was stopped (e.g. a previous stop failed);
            # drop it and rebuild below, even when the bind changed.
            metadata.transport = None
            metadata.bound_eventgroups.clear()
        elif metadata.bind != resolved:
            raise ValidationError(
                "service is already bound with a different SomeIPBind"
            )
        else:
            return

    if not resolved.is_publisher:
        for name in metadata.eventgroups:
            handler = getattr(instance, f"on_{name}", None)
            if (
                not callable(handler)
                or not inspect.iscoroutinefunction(handler)
                or not _accepts_event_handler_args(handler)
            ):
                raise ValidationError(
                    f"subscriber service requires an async "
                    f"on_{name}(event_id, payload) handler"
                )

    transport = _build_transport(metadata, resolved)
    try:
        if resolved.is_publisher:
            for method in metadata.service.methods:
                transport.register_method(method.name, getattr(instance, method.name))
            for group in metadata.eventgroups.values():
                transport.register_eventgroup(group.id, interval=None)
        await transport.start()
        if resolved.is_publisher and transport.sd_protocol is None:
            raise StateError(
                "SOME/IP Service Discovery is unavailable; cannot announce"
            )
        if not resolved.is_publisher:
            for name, group in metadata.eventgroups.items():
                handler = getattr(instance, f"on_{name}")
                await transport.subscribe_eventgroup(group.id, handler)
    except OSError as exc:
        with suppress(Exception):
            await transport.stop()
        raise ValidationError(
            f"cannot bind SOME/IP transport on "
            f"{resolved.local_ip}:{resolved.port}: {exc}"
        ) from exc
    except BaseException:
        with suppress(Exception):
            await transport.stop()
        raise

    metadata.transport = transport
    metadata.bind = resolved


async def _unbind_transport(
    metadata: DeclarativeServiceMetadata,
    *,
    expected: Optional[_SomeIPTransport] = None,
) -> None:
    async with metadata.unbind_lock:
        transport = metadata.transport
        if transport is None:
            metadata.bound_eventgroups.clear()
            return
        if expected is not None and transport is not expected:
            return
        await transport.stop()
        if metadata.transport is transport:
            metadata.transport = None
            metadata.bound_eventgroups.clear()


async def _drain_cleanup(metadata: DeclarativeServiceMetadata) -> None:
    """Wait for scheduled lifecycle teardown before a new start."""
    pending = [task for task in metadata.cleanup_tasks if not task.done()]
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def _track_task(
    metadata: DeclarativeServiceMetadata, task: asyncio.Task[Any], label: str
) -> None:
    metadata.cleanup_tasks.add(task)

    def _done(completed: asyncio.Task[Any]) -> None:
        metadata.cleanup_tasks.discard(completed)
        if completed.cancelled():
            return
        exc = completed.exception()
        if exc is not None:
            logger.warning("SOME/IP %s failed: %s", label, exc)

    task.add_done_callback(_done)


def _schedule_unbind(metadata: DeclarativeServiceMetadata) -> None:
    """Schedule transport teardown from a synchronous lifecycle hook."""
    transport = metadata.transport
    if transport is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(_unbind_transport(metadata, expected=transport))
        except Exception as exc:
            logger.warning("sync SOME/IP transport cleanup failed: %s", exc)
        return

    task = loop.create_task(_unbind_transport(metadata, expected=transport))
    _track_task(metadata, task, "transport cleanup")


def _install_lifecycle_hooks(
    manager: LifecycleManager,
    descriptor: ServiceModel,
    metadata: DeclarativeServiceMetadata,
) -> None:
    """Keep manager-driven start/stop in sync with the SOME/IP transport."""
    key = id(manager)
    if key in metadata.hooked_lifecycles:
        return

    def pre_start(service: ServiceModel) -> None:
        if service is not descriptor or metadata.bind is None:
            return
        for task in list(metadata.cleanup_tasks):
            if task.done():
                metadata.cleanup_tasks.discard(task)
        transport = metadata.transport
        if transport is None or not transport.is_started or metadata.cleanup_tasks:
            raise StateError(
                "declarative service has a bind but no active transport; "
                "call Service.start(bind=...) instead of manager start_all()"
            )

    def stop_hook(service: ServiceModel) -> None:
        if service is descriptor:
            _schedule_unbind(metadata)

    async def async_stop_hook(service: ServiceModel) -> None:
        if service is not descriptor:
            return
        transport = metadata.transport
        if transport is not None:
            await _unbind_transport(metadata, expected=transport)

    manager.add_on_pre_start_hook(pre_start)
    manager.add_on_stop_hook(stop_hook)
    manager.add_on_terminate_hook(stop_hook)
    manager.add_async_on_stop_hook(async_stop_hook)
    manager.add_async_on_terminate_hook(async_stop_hook)
    metadata.hooked_lifecycles.add(key)


async def _start(
    cls: type,
    container: Optional[Container] = None,
    *,
    lifecycle: Optional[LifecycleManager] = None,
    instance: Any = None,
    bind: Any = None,
) -> ServiceModel:
    """Create the instance, run ``on_start`` and move the service to RUNNING."""
    metadata = _metadata(cls)
    _reject_reentrant(metadata)
    async with metadata.lifecycle_lock:
        metadata.lock_owner = asyncio.current_task()
        try:
            return await _start_locked(
                cls, metadata, container, lifecycle, instance, bind
            )
        finally:
            metadata.lock_owner = None


async def _start_locked(
    cls: type,
    metadata: DeclarativeServiceMetadata,
    container: Optional[Container],
    lifecycle: Optional[LifecycleManager],
    instance: Any,
    bind: Any = None,
) -> ServiceModel:
    descriptor = metadata.service
    if descriptor.status is ServiceStatus.TERMINATED:
        raise StateError(f"Service {descriptor.name} is terminated")

    # A manager-driven stop schedules teardown; finish it before deciding
    # whether to reuse or rebuild the transport.
    await _drain_cleanup(metadata)

    previous_manager = metadata.lifecycle
    previous_status = descriptor.status
    previous_bind = metadata.bind
    previous_transport = metadata.transport

    # A bare restart reuses the manager/container from the last successful start.
    if lifecycle is None and container is None and previous_manager is not None:
        lifecycle = previous_manager
        container = previous_manager.container

    manager = lifecycle
    if manager is not None:
        lifecycle_container = manager.container
        if container is None:
            container = lifecycle_container
        elif container is not lifecycle_container:
            raise ValidationError("container must match lifecycle.container")
    elif container is not None:
        if previous_manager is not None and previous_manager.container is container:
            manager = previous_manager
        else:
            manager = LifecycleManager(container)

    added = False
    created_instance = False
    on_start_ran = False
    effective_bind = bind if bind is not None else metadata.bind
    try:
        if container is not None:
            existing = container.get_service(descriptor.id)
            if existing is descriptor:
                pass
            elif existing is not None:
                raise DuplicateError(f"Service id {descriptor.id} already exists")
            else:
                container.add_service(descriptor)
                added = True

        if descriptor.status is ServiceStatus.RUNNING:
            if bind is not None:
                raise StateError("service is already running; stop before rebinding")
            if manager is not None:
                should_publish = metadata.lifecycle is not manager or added
                metadata.lifecycle = manager
                _install_lifecycle_hooks(manager, descriptor, metadata)
                if should_publish:
                    await manager.apublish_ready(descriptor)
            return descriptor

        if manager is not None:
            manager.ensure_dependencies(descriptor)

        if instance is not None:
            metadata.instance = instance
        if metadata.instance is None:
            metadata.instance = cls()
            created_instance = True

        on_start = getattr(metadata.instance, "on_start", None)
        if on_start is not None:
            result = on_start()
            if inspect.isawaitable(result):
                await result
            on_start_ran = True

        if effective_bind is not None:
            await _bind_transport(metadata, metadata.instance, effective_bind)

        if manager is not None:
            await manager.astart_service(descriptor.id)
        else:
            if descriptor.status is ServiceStatus.INIT:
                descriptor.register()
            descriptor.start()

        metadata.lifecycle = manager
        if manager is not None:
            _install_lifecycle_hooks(manager, descriptor, metadata)
        return descriptor
    except BaseException:
        if (
            descriptor.status is ServiceStatus.RUNNING
            and previous_status is not ServiceStatus.RUNNING
        ):
            with suppress(Exception):
                descriptor.stop()
        if on_start_ran and metadata.instance is not None:
            on_stop = getattr(metadata.instance, "on_stop", None)
            if on_stop is not None:
                try:
                    result = on_stop()
                    if inspect.isawaitable(result):
                        await result
                except Exception:
                    pass
                finally:
                    if created_instance:
                        metadata.instance = None
            elif created_instance:
                metadata.instance = None
        elif created_instance and metadata.instance is not None:
            metadata.instance = None
        if metadata.transport is not previous_transport:
            with suppress(Exception):
                await _unbind_transport(metadata)
        metadata.bind = previous_bind
        if (
            added
            and container is not None
            and container.get_service(descriptor.id) is descriptor
        ):
            container.remove_service(descriptor.id)
        metadata.lifecycle = previous_manager
        raise


async def _stop(
    cls: type,
    *,
    lifecycle: Optional[LifecycleManager] = None,
) -> ServiceModel:
    """Run ``on_stop`` and move a RUNNING service to STOPPED (idempotent)."""
    metadata = _metadata(cls)
    _reject_reentrant(metadata)
    async with metadata.lifecycle_lock:
        metadata.lock_owner = asyncio.current_task()
        try:
            return await _stop_locked(cls, metadata, lifecycle)
        finally:
            metadata.lock_owner = None


async def _stop_locked(
    cls: type,
    metadata: DeclarativeServiceMetadata,
    lifecycle: Optional[LifecycleManager],
) -> ServiceModel:
    descriptor = metadata.service
    if descriptor.status is not ServiceStatus.RUNNING:
        # Retry a transport teardown that previously failed or was left to the
        # lifecycle manager's stop hook.
        if metadata.transport is not None:
            await _unbind_transport(metadata)
        return descriptor

    if (
        lifecycle is not None
        and metadata.lifecycle is not None
        and lifecycle is not metadata.lifecycle
    ):
        raise ValidationError("lifecycle must be the manager used to start")

    manager = lifecycle or metadata.lifecycle
    if manager is not None and manager.container.get_service(descriptor.id) is not (
        descriptor
    ):
        raise ValidationError("lifecycle container does not hold this service")

    errors: list[BaseException] = []
    if manager is not None:
        try:
            manager.stop_service(descriptor.id)
        except BaseException as exc:
            errors.append(exc)
    else:
        descriptor.stop()

    if descriptor.status is ServiceStatus.STOPPED:
        if metadata.instance is not None:
            on_stop = getattr(metadata.instance, "on_stop", None)
            if on_stop is not None:
                try:
                    result = on_stop()
                    if inspect.isawaitable(result):
                        await result
                except BaseException as exc:
                    errors.append(exc)
        if manager is not None:
            try:
                await manager.apublish_stopped(descriptor, terminated=False)
            except BaseException as exc:
                errors.append(exc)

    try:
        await _unbind_transport(metadata)
    except BaseException as exc:
        errors.append(exc)

    if errors:
        first = errors[0]
        if len(errors) > 1:
            raise first from errors[1]
        raise first
    return descriptor


async def _reset(cls: type) -> ServiceModel:
    """Clear runtime state for a non-running declarative service.

    Intended for tests or host teardown after ``stop()``.  It clears the
    instance, lifecycle manager, bind, transport and deferred cleanup, but it
    does not change the descriptor's FSM status: ``TERMINATED`` stays terminal
    and ``STOPPED`` can still be started again.
    """
    metadata = _metadata(cls)
    _reject_reentrant(metadata)
    async with metadata.lifecycle_lock:
        metadata.lock_owner = asyncio.current_task()
        try:
            if metadata.service.status is ServiceStatus.RUNNING:
                raise StateError("stop the service before reset()")
            current_loop = asyncio.get_running_loop()
            for task in list(metadata.cleanup_tasks):
                if task.get_loop() is not current_loop:
                    metadata.cleanup_tasks.discard(task)
            await _drain_cleanup(metadata)
            await _unbind_transport(metadata)
            metadata.instance = None
            metadata.lifecycle = None
            metadata.bind = None
            metadata.bound_eventgroups.clear()
            metadata.cleanup_tasks.clear()
            metadata.hooked_lifecycles.clear()
            return metadata.service
        finally:
            metadata.lock_owner = None


async def start_services(
    classes: Iterable[type],
    container: Container,
    *,
    instances: Optional[Mapping[int, Any]] = None,
    lifecycle: Optional[LifecycleManager] = None,
) -> List[ServiceModel]:
    """Start declarative services in dependency order, running ``on_start``.

    The helper registers all descriptors first, then walks
    ``LifecycleManager.dependency_resolver.startup_order()``.  Services already
    RUNNING are skipped.  On failure, already-started services are stopped in
    reverse order before the exception is re-raised.

    ``instances`` maps service id to the implementation instance; omitted ids
    let ``start()`` construct one.  Non-declarative services in the container
    are ignored, but must already be RUNNING if a declarative service depends
    on them.
    """
    class_list: List[Any] = list(classes)
    if not class_list:
        return []

    by_id: Dict[int, Any] = {}
    for cls in class_list:
        descriptor = _metadata(cls).service
        if descriptor.id in by_id:
            raise DuplicateError(
                f"duplicate declarative service id {descriptor.id:#06x}"
            )
        by_id[descriptor.id] = cls

    provided = dict(instances or {})
    unknown = set(provided) - set(by_id)
    if unknown:
        raise ValidationError(
            "instances contains ids not present in classes: "
            + ", ".join(f"{service_id:#06x}" for service_id in sorted(unknown))
        )

    manager = lifecycle or LifecycleManager(container)
    if manager.container is not container:
        raise ValidationError("lifecycle.container must be the supplied container")

    for cls in class_list:
        cls.register(container)

    started: List[Any] = []
    try:
        for service_id in manager.dependency_resolver.startup_order():
            cls = by_id.get(service_id)
            if cls is None:
                continue
            if cls.service_descriptor().status is ServiceStatus.RUNNING:
                continue
            await cls.start(
                instance=provided.get(service_id),
                lifecycle=manager,
            )
            started.append(cls)
    except BaseException:
        for cls in reversed(started):
            with suppress(Exception):
                await cls.stop(lifecycle=manager)
        raise

    return [
        by_id[service_id].service_descriptor()
        for service_id in manager.dependency_resolver.startup_order()
        if service_id in by_id
    ]


async def stop_services(
    classes: Iterable[type],
    *,
    lifecycle: Optional[LifecycleManager] = None,
) -> List[ServiceModel]:
    """Stop declarative services in reverse dependency order, running ``on_stop``.

    Without ``lifecycle``, the manager recorded by the services' ``start()`` is
    used.  All requested services are attempted; the first error is re-raised
    after the rest have been stopped.
    """
    class_list: List[Any] = list(classes)
    if not class_list:
        return []

    by_id: Dict[int, Any] = {}
    for cls in class_list:
        descriptor = _metadata(cls).service
        if descriptor.id in by_id:
            raise DuplicateError(
                f"duplicate declarative service id {descriptor.id:#06x}"
            )
        by_id[descriptor.id] = cls

    manager = lifecycle
    if manager is None:
        for cls in class_list:
            candidate = _metadata(cls).lifecycle
            if candidate is None:
                raise StateError(
                    f"service {cls.__name__} has no lifecycle manager; "
                    "pass lifecycle= explicitly"
                )
            if manager is None:
                manager = candidate
            elif candidate is not manager:
                raise ValidationError(
                    "declarative services were started with different "
                    "lifecycle managers"
                )
    assert manager is not None

    errors: List[BaseException] = []
    for service_id in manager.dependency_resolver.shutdown_order():
        cls = by_id.get(service_id)
        if cls is None:
            continue
        try:
            await cls.stop(lifecycle=manager)
        except BaseException as exc:
            errors.append(exc)

    if errors:
        first = errors[0]
        if len(errors) > 1:
            raise first from errors[1]
        raise first

    return [
        by_id[service_id].service_descriptor()
        for service_id in manager.dependency_resolver.shutdown_order()
        if service_id in by_id
    ]


def service(
    *,
    service_id: int,
    name: Optional[str] = None,
    version: Version = "1.0.0",
    instance_id: Optional[int] = None,
    events: Iterable[Event] = (),
    endpoints: Iterable[Endpoint] = (),
    dependencies: Iterable[ServiceDependency] = (),
) -> Callable[[type], type]:
    """Declare a class as a tinySOA service.

    The decorated class receives generated class helpers:

    - ``service_descriptor()`` -> the generated :class:`Service`;
    - ``service_metadata()`` -> the declarative metadata (instance, lifecycle);
    - ``register(container)`` -> add the descriptor to a ``Container``;
    - ``await start(container=None, *, lifecycle=None, instance=None,
      bind=None)`` -> check local required dependencies, run ``on_start``,
      optionally attach SOME/IP via ``bind``, and move the descriptor to
      RUNNING;
    - ``await stop(*, lifecycle=None)`` -> move a RUNNING descriptor to
      STOPPED, publish lifecycle events when a ``LifecycleManager`` is
      available, then run ``on_stop``;
    - ``await reset()`` -> clear runtime state (instance/lifecycle/bind/
      transport) for a non-running service; the FSM status is unchanged.

    When a container is available the descriptor is started through a
    ``LifecycleManager`` (the supplied one or a default manager for the
    container), so dependency checks, hooks and control-plane events use the
    same path as imperative services.  ``on_start`` / ``on_stop`` may be sync or
    async and must not re-enter ``start`` / ``stop``.
    """
    _validate_id(service_id, "service_id")
    if instance_id is not None:
        _validate_id(instance_id, "instance_id")
    normalized_version = _normalize_version(version)

    def decorate(cls: type) -> type:
        if _SERVICE_ATTR in cls.__dict__:
            raise ValidationError("class is already decorated with @Service")
        for reserved in _RESERVED_NAMES:
            if reserved in cls.__dict__:
                raise ValidationError(
                    f"@Service class cannot define reserved attribute '{reserved}'"
                )

        rpc_methods = _collect_rpc_methods(cls)
        eventgroups = _collect_eventgroups(cls)
        collisions = set(eventgroups) & set(_RESERVED_NAMES)
        if collisions:
            raise ValidationError(
                "@Service eventgroup names collide with generated API: "
                f"{sorted(collisions)}"
            )
        declared_events = list(events)
        for event in declared_events:
            if not isinstance(event, Event):
                raise ValidationError("@Service events must be Event instances")
            _validate_event_id(event.id)
        descriptor = ServiceModel(
            name=name or cls.__name__,
            id=service_id,
            version=normalized_version,
            methods=rpc_methods,
            events=_merge_events(declared_events, eventgroups),
            endpoints=list(endpoints),
            dependencies=list(dependencies),
        )
        metadata = DeclarativeServiceMetadata(
            service=descriptor,
            implementation=cls,
            instance_id=instance_id,
            rpc_methods=MappingProxyType(
                {method.name: method for method in rpc_methods}
            ),
            eventgroups=MappingProxyType(dict(eventgroups)),
        )

        setattr(cls, _SERVICE_ATTR, metadata)
        setattr(cls, "service_descriptor", classmethod(_service_descriptor))
        setattr(cls, "service_metadata", classmethod(_service_metadata))
        setattr(cls, "register", classmethod(_register))
        setattr(cls, "start", classmethod(_start))
        setattr(cls, "stop", classmethod(_stop))
        setattr(cls, "reset", classmethod(_reset))
        return cls

    return decorate


# Capitalized alias matching the design document's ``@Service`` spelling.
Service = service

__all__ = [
    "BoundEventGroup",
    "DeclarativeServiceMetadata",
    "EventGroup",
    "RpcMetadata",
    "Service",
    "SomeIPBind",
    "eventgroup",
    "rpc",
    "service",
    "start_services",
    "stop_services",
]

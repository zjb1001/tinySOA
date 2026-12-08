from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import (
    Any,
    Dict,
    List,
    Mapping,
    Optional,
    Tuple,
    Type,
    TypeVar,
)

from tinysoa.core.errors import ValidationError

from .bindings import EventBusConfig, EventBusKind, TopicBinding


class LogLevel(str, Enum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


@dataclass
class ServiceConfig:
    """Configuration for a service."""

    name: str
    version: str = "1.0.0"
    host: str = "localhost"
    port: int = 8080
    protocol: str = "tcp"
    timeout: float = 30.0
    max_retries: int = 3

    def validate(self) -> None:
        """Validate service configuration."""
        if not self.name:
            raise ValidationError("Service name is required")
        if not (0 < self.port < 65536):
            raise ValidationError(f"Invalid port: {self.port}")
        if self.timeout <= 0:
            raise ValidationError(f"Timeout must be positive: {self.timeout}")
        if self.max_retries < 0:
            raise ValidationError(
                f"max_retries must be non-negative: {self.max_retries}"
            )


@dataclass
class RuntimeConfig:
    """Runtime configuration."""

    thread_pool_size: int = 10
    enable_health_check: bool = True
    health_check_interval: float = 60.0
    graceful_shutdown_timeout: float = 30.0

    def validate(self) -> None:
        """Validate runtime configuration."""
        if self.thread_pool_size <= 0:
            raise ValidationError(
                f"thread_pool_size must be positive: {self.thread_pool_size}"
            )
        if self.health_check_interval <= 0:
            raise ValidationError("health_check_interval must be positive")
        if self.graceful_shutdown_timeout < 0:
            raise ValidationError("graceful_shutdown_timeout must be non-negative")


@dataclass
class LoggingConfig:
    """Logging configuration."""

    level: LogLevel = LogLevel.INFO
    format: str = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
    output: str = "stdout"
    file_path: Optional[str] = None

    def validate(self) -> None:
        """Validate logging configuration."""
        if self.output not in ("stdout", "stderr", "file"):
            raise ValidationError(f"Invalid output: {self.output}")
        if self.output == "file" and not self.file_path:
            raise ValidationError("file_path is required when output is 'file'")


@dataclass
class ObservabilityConfig:
    """Observability configuration."""

    enable_metrics: bool = True
    enable_tracing: bool = False
    metrics_port: int = 9090
    tracing_endpoint: Optional[str] = None

    def validate(self) -> None:
        """Validate observability configuration."""
        if self.metrics_port and not (0 < self.metrics_port < 65536):
            raise ValidationError(f"Invalid metrics_port: {self.metrics_port}")
        if self.enable_tracing and not self.tracing_endpoint:
            raise ValidationError(
                "tracing_endpoint is required when enable_tracing is True"
            )


T = TypeVar("T")


def _require_int(
    value: Any,
    field_name: str,
    *,
    minimum: int,
    maximum: Optional[int] = None,
) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(f"{field_name} must be an integer, got {value!r}")
    if value < minimum or (maximum is not None and value > maximum):
        bounds = f"{minimum}..{maximum}" if maximum is not None else f">= {minimum}"
        raise ValidationError(f"{field_name} must be in {bounds}, got {value}")
    return value


def _coerce_version(value: Any) -> Tuple[int, int]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValidationError("service.version must be a (major, minor) tuple/list")
    major = _require_int(value[0], "service.version[0]", minimum=0, maximum=0xFF)
    minor = _require_int(value[1], "service.version[1]", minimum=0, maximum=0xFFFFFFFF)
    return (major, minor)


def _split_host_port(value: str, field_name: str) -> Tuple[str, int]:
    """Parse ``host:port`` or ``[IPv6]:port`` without opening sockets."""
    if not isinstance(value, str) or not value:
        raise ValidationError(f"{field_name} must be a non-empty string")

    if value.startswith("["):
        closing = value.find("]")
        if closing < 0 or closing + 1 >= len(value) or value[closing + 1] != ":":
            raise ValidationError(f"{field_name} must be [IPv6]:port, got {value!r}")
        host = value[1:closing]
        port_text = value[closing + 2 :]
    else:
        if value.count(":") != 1:
            raise ValidationError(
                f"{field_name} must be host:port (bracket IPv6 hosts), got {value!r}"
            )
        host, port_text = value.split(":", 1)

    if not host:
        raise ValidationError(f"{field_name} host must be non-empty")
    if not port_text.isdecimal():
        raise ValidationError(
            f"{field_name} port must be an integer, got {port_text!r}"
        )
    try:
        port = int(port_text)
    except ValueError as exc:
        raise ValidationError(
            f"{field_name} port must be an integer, got {port_text!r}"
        ) from exc
    if not (1 <= port <= 65535):
        raise ValidationError(f"{field_name} port must be in 1..65535, got {port}")
    return host, port


def _build_section(section: str, cls: Type[T], data: Optional[Mapping[str, Any]]) -> T:
    """Build a dataclass section, rejecting unknown keys with ValidationError."""
    payload: Mapping[str, Any] = {} if data is None else data
    if not isinstance(payload, Mapping):
        raise ValidationError(f"{section} config must be a mapping")
    known = set(getattr(cls, "__dataclass_fields__", {}))
    unknown = set(payload) - known
    if unknown:
        raise ValidationError(f"Unknown {section} field(s): {sorted(unknown, key=str)}")
    try:
        return cls(**payload)  # type: ignore[call-arg]
    except TypeError as exc:
        raise ValidationError(f"Invalid {section} config: {exc}") from exc


@dataclass
class ServiceIdentityConfig:
    """SOME/IP identity of the local service (the design's ``service:`` block).

    This is distinct from the legacy plural ``services`` list, which describes
    remote/consumer service entries.  ``version`` is a ``(major, minor)`` tuple,
    unlike the semver string on :class:`ServiceConfig`.
    """

    service_id: int = 0
    instance_id: int = 0
    version: Tuple[int, int] = (1, 0)

    def __post_init__(self) -> None:
        object.__setattr__(self, "version", _coerce_version(self.version))

    def validate(self) -> None:
        _require_int(self.service_id, "service.service_id", minimum=0, maximum=0xFFFF)
        _require_int(self.instance_id, "service.instance_id", minimum=0, maximum=0xFFFF)
        _coerce_version(self.version)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "service_id": self.service_id,
            "instance_id": self.instance_id,
            "version": list(self.version),
        }


@dataclass
class NetworkConfig:
    """Network endpoints. Strings are preserved for lossless round-trips."""

    bind: str = "0.0.0.0:30490"
    multicast: Optional[str] = None

    def validate(self) -> None:
        _split_host_port(self.bind, "network.bind")
        if self.multicast is not None:
            _split_host_port(self.multicast, "network.multicast")

    def bind_endpoint(self) -> Tuple[str, int]:
        return _split_host_port(self.bind, "network.bind")

    def multicast_endpoint(self) -> Optional[Tuple[str, int]]:
        if self.multicast is None:
            return None
        return _split_host_port(self.multicast, "network.multicast")


@dataclass
class ClientConfig:
    """Client-side call defaults. ``timeout_ms`` is milliseconds."""

    timeout_ms: int = 500
    retries: int = 2
    lb_policy: str = "round_robin"

    def validate(self) -> None:
        _require_int(self.timeout_ms, "client.timeout_ms", minimum=1)
        _require_int(self.retries, "client.retries", minimum=0)
        if not isinstance(self.lb_policy, str) or not self.lb_policy:
            raise ValidationError("client.lb_policy must be a non-empty string")


@dataclass
class InterceptorConfig:
    """One interceptor entry: ``{type: metrics, ...inline options}``."""

    type: str
    options: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not isinstance(self.type, str) or not self.type:
            raise ValidationError("interceptor.type must be a non-empty string")
        if not isinstance(self.options, Mapping):
            raise ValidationError("interceptor.options must be a mapping")
        for key in self.options:
            if not isinstance(key, str):
                raise ValidationError("interceptor option keys must be strings")
            if key == "type":
                raise ValidationError("interceptor options must not redefine 'type'")

    @classmethod
    def from_dict(cls, data: Any) -> "InterceptorConfig":
        if isinstance(data, str):
            data = {"type": data}
        if not isinstance(data, Mapping):
            raise ValidationError("interceptor entries must be mappings or strings")

        payload = dict(data)
        interceptor_type = payload.pop("type", None)
        explicit_options = payload.pop("options", None)

        if not isinstance(interceptor_type, str) or not interceptor_type:
            raise ValidationError("interceptor requires a non-empty 'type'")

        if explicit_options is None:
            options: Dict[str, Any] = {}
        elif isinstance(explicit_options, Mapping):
            options = dict(explicit_options)
        else:
            raise ValidationError("interceptor.options must be a mapping")

        # Inline keys win over an explicit ``options`` map, matching the design
        # YAML where all options are written next to ``type``.
        options.update(payload)
        return cls(type=interceptor_type, options=options)

    def to_dict(self) -> Dict[str, Any]:
        result = dict(self.options)
        result["type"] = self.type
        return result


@dataclass
class CodecConfig:
    """Request/response codec names (free-form; JSON is the runtime default)."""

    request: str = "json"
    response: str = "json"

    def validate(self) -> None:
        for name in ("request", "response"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ValidationError(f"codec.{name} must be a non-empty string")


@dataclass
class RegistryConfig:
    """Registry housekeeping intervals."""

    cleanup_interval_s: int = 60
    heartbeat_timeout_s: int = 10

    def validate(self) -> None:
        _require_int(
            self.cleanup_interval_s,
            "registry.cleanup_interval_s",
            minimum=1,
        )
        _require_int(
            self.heartbeat_timeout_s,
            "registry.heartbeat_timeout_s",
            minimum=1,
        )


@dataclass
class EventBusBindingConfig:
    """One ``topic -> transport identity`` binding in the config schema."""

    topic: str
    options: Dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not isinstance(self.topic, str) or not self.topic:
            raise ValidationError("eventbus.bindings[].topic must be non-empty")
        if not isinstance(self.options, Mapping):
            raise ValidationError("eventbus.bindings[].options must be a mapping")
        for key in self.options:
            if not isinstance(key, str):
                raise ValidationError(
                    "eventbus.bindings[].options keys must be strings"
                )

    @classmethod
    def from_dict(cls, data: Any) -> "EventBusBindingConfig":
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise ValidationError("eventbus.bindings entries must be mappings")
        unknown = set(data) - {"topic", "options"}
        if unknown:
            raise ValidationError(
                f"Unknown eventbus.bindings field(s): {sorted(unknown, key=str)}"
            )
        options = data.get("options", {})
        if not isinstance(options, Mapping):
            raise ValidationError("eventbus.bindings[].options must be a mapping")
        binding = cls(topic=data.get("topic", ""), options=dict(options))
        binding.validate()
        return binding

    def to_dict(self) -> Dict[str, Any]:
        return {"topic": self.topic, "options": dict(self.options)}


@dataclass
class EventBusSettings:
    """The ``eventbus`` config section (kind/options/bindings)."""

    kind: str = EventBusKind.INMEMORY.value
    options: Dict[str, Any] = field(default_factory=dict)
    bindings: List[EventBusBindingConfig] = field(default_factory=list)

    def validate(self) -> None:
        try:
            kind = EventBusKind(str(self.kind).lower())
        except ValueError as exc:
            raise ValidationError(f"Invalid eventbus.kind: {self.kind!r}") from exc
        if not isinstance(self.options, Mapping):
            raise ValidationError("eventbus.options must be a mapping")
        for key in self.options:
            if not isinstance(key, str):
                raise ValidationError("eventbus.options keys must be strings")
        if not isinstance(self.bindings, list):
            raise ValidationError("eventbus.bindings must be a list")
        for binding in self.bindings:
            if not isinstance(binding, EventBusBindingConfig):
                raise ValidationError(
                    "eventbus.bindings entries must be EventBusBindingConfig"
                )
            binding.validate()
        if kind is EventBusKind.SOMEIP and not self.bindings:
            raise ValidationError(
                "eventbus.kind='someip' requires at least one binding"
            )
        # Local import avoids a schema <-> factory import cycle at module load.
        from .factory import create_event_bus

        create_event_bus(self.to_event_bus_config())

    @classmethod
    def from_dict(cls, data: Any) -> "EventBusSettings":
        if data is None:
            return cls()
        if isinstance(data, cls):
            return data
        if not isinstance(data, Mapping):
            raise ValidationError("eventbus config must be a mapping")

        unknown = set(data) - {"kind", "options", "bindings"}
        if unknown:
            raise ValidationError(
                f"Unknown eventbus field(s): {sorted(unknown, key=str)}"
            )

        kind = data.get("kind", EventBusKind.INMEMORY.value)
        if isinstance(kind, EventBusKind):
            kind = kind.value
        else:
            kind = str(kind).lower()

        options = data.get("options", {})
        if not isinstance(options, Mapping):
            raise ValidationError("eventbus.options must be a mapping")

        bindings_data = data.get("bindings", [])
        if not isinstance(bindings_data, list):
            raise ValidationError("eventbus.bindings must be a list")

        settings = cls(
            kind=kind,
            options=dict(options),
            bindings=[EventBusBindingConfig.from_dict(item) for item in bindings_data],
        )
        settings.validate()
        return settings

    def to_event_bus_config(self) -> EventBusConfig:
        try:
            kind = EventBusKind(str(self.kind).lower())
        except ValueError as exc:
            raise ValidationError(f"Invalid eventbus.kind: {self.kind!r}") from exc
        return EventBusConfig(
            kind=kind,
            bindings=tuple(
                TopicBinding(topic=binding.topic, options=dict(binding.options))
                for binding in self.bindings
            ),
            options=dict(self.options),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "kind": self.kind,
            "options": dict(self.options),
            "bindings": [binding.to_dict() for binding in self.bindings],
        }


@dataclass
class Config:
    """Root configuration schema for tinySOA."""

    services: List[ServiceConfig] = field(default_factory=list)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    observability: ObservabilityConfig = field(default_factory=ObservabilityConfig)
    custom: Dict[str, Any] = field(default_factory=dict)
    service: Optional[ServiceIdentityConfig] = None
    network: NetworkConfig = field(default_factory=NetworkConfig)
    client: ClientConfig = field(default_factory=ClientConfig)
    interceptors: List[InterceptorConfig] = field(default_factory=list)
    codec: CodecConfig = field(default_factory=CodecConfig)
    registry: RegistryConfig = field(default_factory=RegistryConfig)
    eventbus: EventBusSettings = field(default_factory=EventBusSettings)

    def validate(self) -> None:
        """Validate the entire configuration."""
        self.runtime.validate()
        self.logging.validate()
        self.observability.validate()
        self.network.validate()
        self.client.validate()
        self.codec.validate()
        self.registry.validate()
        self.eventbus.validate()

        if not isinstance(self.custom, Mapping):
            raise ValidationError("custom config must be a mapping")

        if self.service is not None:
            self.service.validate()
        if not isinstance(self.interceptors, list):
            raise ValidationError("interceptors must be a list")
        for interceptor in self.interceptors:
            interceptor.validate()

        for svc_config in self.services:
            svc_config.validate()

        # Check for duplicate service names
        names = [s.name for s in self.services]
        if len(names) != len(set(names)):
            raise ValidationError("Duplicate service names found")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Config":
        """Create Config from dictionary.

        Top-level unknown keys are ignored for backward compatibility; unknown
        keys inside known sections are rejected with ``ValidationError``.
        """
        data = data or {}
        if not isinstance(data, Mapping):
            raise ValidationError("config must be a mapping")

        services_data = data.get("services") or []
        if not isinstance(services_data, list):
            raise ValidationError("services must be a list")
        services = [
            _build_section(f"services[{index}]", ServiceConfig, item)
            for index, item in enumerate(services_data)
        ]

        runtime = _build_section("runtime", RuntimeConfig, data.get("runtime"))

        logging_raw = data.get("logging")
        if logging_raw is None:
            logging_data: Dict[str, Any] = {}
        elif isinstance(logging_raw, Mapping):
            logging_data = dict(logging_raw)
        else:
            raise ValidationError("logging config must be a mapping")

        if "level" in logging_data:
            level = logging_data["level"]
            if isinstance(level, LogLevel):
                logging_data["level"] = level
            else:
                try:
                    logging_data["level"] = LogLevel(str(level).lower())
                except ValueError as exc:
                    raise ValidationError(f"Invalid logging.level: {level!r}") from exc
        logging = _build_section("logging", LoggingConfig, logging_data)

        observability = _build_section(
            "observability", ObservabilityConfig, data.get("observability")
        )
        network = _build_section("network", NetworkConfig, data.get("network"))
        client = _build_section("client", ClientConfig, data.get("client"))
        codec = _build_section("codec", CodecConfig, data.get("codec"))
        registry = _build_section("registry", RegistryConfig, data.get("registry"))
        eventbus = EventBusSettings.from_dict(data.get("eventbus"))

        service_data = data.get("service")
        service = (
            _build_section("service", ServiceIdentityConfig, service_data)
            if service_data is not None
            else None
        )

        interceptors_data = data.get("interceptors") or []
        if not isinstance(interceptors_data, list):
            raise ValidationError("interceptors must be a list")
        interceptors = [InterceptorConfig.from_dict(item) for item in interceptors_data]

        custom_data = data.get("custom")
        if custom_data is None:
            custom: Dict[str, Any] = {}
        elif isinstance(custom_data, Mapping):
            custom = dict(custom_data)
        else:
            raise ValidationError("custom config must be a mapping")

        return cls(
            services=services,
            runtime=runtime,
            logging=logging,
            observability=observability,
            service=service,
            network=network,
            client=client,
            interceptors=interceptors,
            codec=codec,
            registry=registry,
            eventbus=eventbus,
            custom=custom,
        )

    def to_dict(self) -> Dict[str, Any]:
        """Convert Config to dictionary."""
        result: Dict[str, Any] = {
            "services": [
                {
                    "name": s.name,
                    "version": s.version,
                    "host": s.host,
                    "port": s.port,
                    "protocol": s.protocol,
                    "timeout": s.timeout,
                    "max_retries": s.max_retries,
                }
                for s in self.services
            ],
            "runtime": {
                "thread_pool_size": self.runtime.thread_pool_size,
                "enable_health_check": self.runtime.enable_health_check,
                "health_check_interval": self.runtime.health_check_interval,
                "graceful_shutdown_timeout": self.runtime.graceful_shutdown_timeout,
            },
            "logging": {
                "level": self.logging.level.value,
                "format": self.logging.format,
                "output": self.logging.output,
                "file_path": self.logging.file_path,
            },
            "observability": {
                "enable_metrics": self.observability.enable_metrics,
                "enable_tracing": self.observability.enable_tracing,
                "metrics_port": self.observability.metrics_port,
                "tracing_endpoint": self.observability.tracing_endpoint,
            },
            "network": {
                "bind": self.network.bind,
                "multicast": self.network.multicast,
            },
            "client": {
                "timeout_ms": self.client.timeout_ms,
                "retries": self.client.retries,
                "lb_policy": self.client.lb_policy,
            },
            "interceptors": [
                interceptor.to_dict() for interceptor in self.interceptors
            ],
            "codec": {
                "request": self.codec.request,
                "response": self.codec.response,
            },
            "registry": {
                "cleanup_interval_s": self.registry.cleanup_interval_s,
                "heartbeat_timeout_s": self.registry.heartbeat_timeout_s,
            },
            "eventbus": self.eventbus.to_dict(),
            "custom": self.custom,
        }
        if self.service is not None:
            result["service"] = self.service.to_dict()
        return result


ConfigSchema = Config  # Alias for backward compatibility

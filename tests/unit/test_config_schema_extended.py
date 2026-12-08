"""Extended configuration schema (design/06-configuration.md sections)."""

from __future__ import annotations

import copy
import dataclasses
import json
from tempfile import NamedTemporaryFile

import pytest

from tinysoa.config import (
    ClientConfig,
    CodecConfig,
    Config,
    ConfigLoader,
    InterceptorConfig,
    NetworkConfig,
    RegistryConfig,
    ServiceIdentityConfig,
)
from tinysoa.config.schema import LogLevel
from tinysoa.core.errors import ValidationError

DESIGN_DATA = {
    "service": {"service_id": 0x1234, "instance_id": 0x0001, "version": [1, 0]},
    "network": {"bind": "0.0.0.0:30490", "multicast": "239.0.0.1:30490"},
    "client": {"timeout_ms": 500, "retries": 2, "lb_policy": "round_robin"},
    "interceptors": [
        {"type": "metrics"},
        {"type": "tracing", "sample_rate": 0.1},
    ],
    "codec": {"request": "msgpack", "response": "msgpack"},
    "registry": {"cleanup_interval_s": 60, "heartbeat_timeout_s": 10},
    "logging": {"level": "info", "format": "json"},
}


def test_new_section_defaults() -> None:
    config = Config()
    config.validate()

    assert config.service is None
    assert config.network == NetworkConfig()
    assert config.client == ClientConfig()
    assert config.interceptors == []
    assert config.codec == CodecConfig()
    assert config.registry == RegistryConfig()


def test_design_yaml_dict_parses() -> None:
    config = Config.from_dict(DESIGN_DATA)
    config.validate()

    assert config.service is not None
    assert config.service.service_id == 0x1234
    assert config.service.version == (1, 0)
    assert config.network.bind == "0.0.0.0:30490"
    assert config.network.multicast_endpoint() == ("239.0.0.1", 30490)
    assert config.client.timeout_ms == 500
    assert config.client.lb_policy == "round_robin"
    assert [item.type for item in config.interceptors] == ["metrics", "tracing"]
    assert config.interceptors[1].options == {"sample_rate": 0.1}
    assert config.codec.request == "msgpack"
    assert config.registry.cleanup_interval_s == 60
    assert config.logging.level is LogLevel.INFO
    assert config.logging.format == "json"


def test_roundtrip_is_json_serializable() -> None:
    config = Config.from_dict(DESIGN_DATA)
    config.validate()

    payload = config.to_dict()
    json.dumps(payload)
    restored = Config.from_dict(payload)
    restored.validate()

    assert restored.to_dict() == payload
    assert payload["service"]["version"] == [1, 0]


def test_service_absent_from_to_dict() -> None:
    payload = Config().to_dict()

    assert "service" not in payload


def test_interceptor_inline_and_options_roundtrip() -> None:
    inline = InterceptorConfig.from_dict({"type": "auth", "token": "x"})
    explicit = InterceptorConfig.from_dict(
        {"type": "logging", "options": {"level": "debug"}, "level": "info"}
    )
    shorthand = InterceptorConfig.from_dict("metrics")

    assert inline.options == {"token": "x"}
    assert explicit.options == {"level": "info"}
    assert shorthand.options == {}
    assert inline.to_dict() == {"token": "x", "type": "auth"}
    assert InterceptorConfig.from_dict(inline.to_dict()) == inline


def test_codec_accepts_arbitrary_formats() -> None:
    for codec in ("json", "msgpack", "protobuf", "cbor"):
        config = CodecConfig(request=codec, response=codec)
        config.validate()


def test_null_sections_use_defaults() -> None:
    config = Config.from_dict(
        {"network": None, "interceptors": None, "codec": None, "registry": None}
    )
    config.validate()

    assert config.network == NetworkConfig()
    assert config.interceptors == []
    assert config.codec == CodecConfig()
    assert config.registry == RegistryConfig()


def test_legacy_config_backward_compatible() -> None:
    legacy = {
        "services": [{"name": "echo", "port": 8080}],
        "runtime": {"thread_pool_size": 5},
        "logging": {"level": "debug"},
        "observability": {"enable_metrics": False},
        "custom": {"key": "value"},
    }

    config = Config.from_dict(legacy)
    config.validate()
    payload = config.to_dict()

    assert config.services[0].name == "echo"
    assert config.runtime.thread_pool_size == 5
    assert payload["services"][0]["name"] == "echo"
    assert payload["runtime"]["thread_pool_size"] == 5
    assert payload["observability"]["enable_metrics"] is False
    assert payload["custom"] == {"key": "value"}
    assert payload["network"]["bind"] == "0.0.0.0:30490"


def test_logging_format_accepts_template_and_json() -> None:
    template = "%(asctime)s %(message)s"
    for fmt in (template, "json"):
        config = Config.from_dict({"logging": {"format": fmt}})
        config.validate()
        assert config.logging.format == fmt


def test_service_identity_validation() -> None:
    assert ServiceIdentityConfig(version=[2, 3]).version == (2, 3)

    for kwargs in (
        {"service_id": -1},
        {"service_id": 0x10000},
        {"service_id": True},
        {"instance_id": -1},
        {"instance_id": 0x10000},
    ):
        with pytest.raises(ValidationError):
            ServiceIdentityConfig(**kwargs).validate()

    with pytest.raises(ValidationError):
        ServiceIdentityConfig(version=(1,))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ServiceIdentityConfig(version=(0x100, 0))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ServiceIdentityConfig(version=("1", 0))  # type: ignore[arg-type]


def test_network_validation_and_endpoints() -> None:
    assert NetworkConfig(bind="127.0.0.1:30490").bind_endpoint() == (
        "127.0.0.1",
        30490,
    )
    assert NetworkConfig(bind="[::1]:30490").bind_endpoint() == ("::1", 30490)
    assert (
        NetworkConfig(bind="127.0.0.1:30490", multicast=None).multicast_endpoint()
        is None
    )

    for bind in (
        "",
        "127.0.0.1",
        "::1:30490",
        "host:0",
        "host:70000",
        "host:abc",
        "[::1]30490",
        "[]:30490",
    ):
        with pytest.raises(ValidationError):
            NetworkConfig(bind=bind).validate()

    with pytest.raises(ValidationError):
        NetworkConfig(multicast="not-a-host-port").validate()


def test_client_validation() -> None:
    for config in (
        ClientConfig(timeout_ms=0),
        ClientConfig(timeout_ms=True),  # type: ignore[arg-type]
        ClientConfig(retries=-1),
        ClientConfig(retries=True),  # type: ignore[arg-type]
        ClientConfig(lb_policy=""),
    ):
        with pytest.raises(ValidationError):
            config.validate()


def test_interceptor_validation() -> None:
    with pytest.raises(ValidationError):
        InterceptorConfig.from_dict({})
    with pytest.raises(ValidationError):
        InterceptorConfig.from_dict({"type": ""})
    with pytest.raises(ValidationError):
        InterceptorConfig.from_dict(["metrics"])
    with pytest.raises(ValidationError):
        InterceptorConfig.from_dict({"type": "metrics", "options": "x"})
    bad_keys = InterceptorConfig.from_dict({"type": "metrics", "options": {1: "x"}})
    with pytest.raises(ValidationError):
        bad_keys.validate()

    config = InterceptorConfig("metrics", {"type": "other"})
    with pytest.raises(ValidationError):
        config.validate()
    bad_options = InterceptorConfig("metrics", "x")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        bad_options.validate()


def test_codec_and_registry_validation() -> None:
    with pytest.raises(ValidationError):
        CodecConfig(request="").validate()
    with pytest.raises(ValidationError):
        CodecConfig(response="").validate()

    for config in (
        RegistryConfig(cleanup_interval_s=0),
        RegistryConfig(cleanup_interval_s=True),  # type: ignore[arg-type]
        RegistryConfig(heartbeat_timeout_s=0),
        RegistryConfig(heartbeat_timeout_s=-1),
    ):
        with pytest.raises(ValidationError):
            config.validate()


def test_unknown_nested_keys_raise_validation_error() -> None:
    with pytest.raises(ValidationError, match="Unknown network field"):
        Config.from_dict({"network": {"bogus": 1}})
    with pytest.raises(ValidationError, match="services\\[0\\]"):
        Config.from_dict({"services": [{"name": "echo", "bogus": 1}]})


def test_from_dict_does_not_mutate_input() -> None:
    data = {
        "logging": {"level": "debug"},
        "client": {"timeout_ms": 100},
        "interceptors": [{"type": "metrics", "rate": 1}],
    }
    snapshot = copy.deepcopy(data)

    Config.from_dict(data)

    assert data == snapshot


def test_invalid_log_level_raises_validation_error() -> None:
    with pytest.raises(ValidationError, match="logging.level"):
        Config.from_dict({"logging": {"level": "verbose"}})


def test_log_level_member_and_asdict_roundtrip() -> None:
    config = Config.from_dict({"logging": {"level": LogLevel.WARNING}})
    config.validate()
    assert config.logging.level is LogLevel.WARNING

    from_dict_asdict = Config.from_dict(dataclasses.asdict(Config()))
    from_dict_asdict.validate()


def test_non_mapping_root_and_logging_rejected() -> None:
    with pytest.raises(ValidationError, match="mapping"):
        Config.from_dict([1, 2, 3])  # type: ignore[arg-type]
    with pytest.raises(ValidationError, match="mapping"):
        Config.from_dict({"logging": "info"})


def test_config_positional_signature_preserved() -> None:
    config = Config([], None, None, None, {"key": "value"})  # type: ignore[arg-type]

    assert config.custom == {"key": "value"}
    assert config.service is None


def test_non_decimal_port_raises_validation_error() -> None:
    with pytest.raises(ValidationError):
        NetworkConfig(bind="host:²").validate()


def test_mixed_type_unknown_keys_raise_validation_error() -> None:
    with pytest.raises(ValidationError, match="Unknown network field"):
        Config.from_dict({"network": {1: "x", "bogus": "y"}})


def test_env_maps_new_sections_and_keeps_zero_int(monkeypatch) -> None:
    monkeypatch.setenv("TINYSOA_NETWORK_BIND", "127.0.0.1:4000")
    monkeypatch.setenv("TINYSOA_CLIENT_TIMEOUT_MS", "0x1F4")
    monkeypatch.setenv("TINYSOA_CLIENT_RETRIES", "0")
    monkeypatch.setenv("TINYSOA_CLIENT_LB_POLICY", "adaptive")
    monkeypatch.setenv("TINYSOA_CODEC_REQUEST", "msgpack")
    monkeypatch.setenv("TINYSOA_REGISTRY_CLEANUP_INTERVAL_S", "30")
    monkeypatch.setenv("TINYSOA_BOGUS_FIELD", "ignored")

    data = ConfigLoader().load_from_env()

    assert data["network"]["bind"] == "127.0.0.1:4000"
    assert data["client"]["timeout_ms"] == 500
    assert data["client"]["retries"] == 0
    assert not isinstance(data["client"]["retries"], bool)
    assert data["client"]["lb_policy"] == "adaptive"
    assert data["codec"]["request"] == "msgpack"
    assert data["registry"]["cleanup_interval_s"] == 30
    assert "bogus" not in data


def test_env_invalid_int_raises(monkeypatch) -> None:
    monkeypatch.setenv("TINYSOA_CLIENT_TIMEOUT_MS", "not-an-int")

    with pytest.raises(ValidationError, match="client.timeout_ms"):
        ConfigLoader().load_from_env()


def test_merge_new_sections_deep_and_list_replace() -> None:
    loader = ConfigLoader()
    base = {
        "client": {"timeout_ms": 500, "retries": 2},
        "interceptors": [{"type": "metrics"}, {"type": "tracing"}],
    }
    override = {
        "client": {"timeout_ms": 800},
        "interceptors": [{"type": "auth"}],
    }

    merged = loader.merge_configs(base, override)

    assert merged["client"] == {"timeout_ms": 800, "retries": 2}
    assert merged["interceptors"] == [{"type": "auth"}]


def test_load_priority_for_new_sections(monkeypatch) -> None:
    loader = ConfigLoader()
    file_data = {"client": {"timeout_ms": 700, "retries": 1}}

    with NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(file_data, f)
        path = f.name

    monkeypatch.setenv("TINYSOA_CLIENT_TIMEOUT_MS", "800")
    try:
        config = loader.load(file_path=path, override={"client": {"timeout_ms": 900}})
    finally:
        import os

        os.unlink(path)

    assert config.client.timeout_ms == 900
    assert config.client.retries == 1

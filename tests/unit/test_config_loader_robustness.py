"""Configuration loader robustness: files, nested custom env, typing."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tinysoa.config import ConfigLoader
from tinysoa.config.schema import Config
from tinysoa.core.errors import ValidationError

PREFIX = "TINYSOA_CFG_ROBUST_"


def _write_json(path: Path, data: object) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("entrypoint", ["load", "load_from_file"])
def test_missing_file_raises(tmp_path: Path, entrypoint: str) -> None:
    missing = tmp_path / "missing.json"
    loader = ConfigLoader()

    with pytest.raises(ValidationError, match="not found"):
        if entrypoint == "load":
            loader.load(file_path=missing)
        else:
            loader.load_from_file(missing)


@pytest.mark.parametrize("entrypoint", ["load", "load_from_file"])
def test_malformed_json_is_wrapped(tmp_path: Path, entrypoint: str) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    loader = ConfigLoader()

    with pytest.raises(ValidationError, match="Failed to parse config file") as info:
        if entrypoint == "load":
            loader.load(file_path=path)
        else:
            loader.load_from_file(path)
    assert isinstance(info.value.__cause__, json.JSONDecodeError)


@pytest.mark.parametrize("entrypoint", ["load", "load_from_file"])
def test_malformed_yaml_is_wrapped(tmp_path: Path, entrypoint: str) -> None:
    pytest.importorskip("yaml")
    path = tmp_path / "bad.yaml"
    path.write_text("foo: [unclosed", encoding="utf-8")
    loader = ConfigLoader()

    with pytest.raises(ValidationError, match="Failed to parse config file"):
        if entrypoint == "load":
            loader.load(file_path=path)
        else:
            loader.load_from_file(path)


def test_directory_path_is_wrapped(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="Failed to read config file"):
        ConfigLoader().load(file_path=tmp_path)


@pytest.mark.parametrize("entrypoint", ["load", "load_from_file"])
def test_top_level_non_mapping_is_rejected(tmp_path: Path, entrypoint: str) -> None:
    path = _write_json(tmp_path / "list.json", [1, 2])
    loader = ConfigLoader()

    with pytest.raises(ValidationError, match="must contain a mapping"):
        if entrypoint == "load":
            loader.load(file_path=path)
        else:
            loader.load_from_file(path)


def test_empty_file_uses_defaults(tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    path.write_text("", encoding="utf-8")

    config = ConfigLoader().load(file_path=path)

    assert config.runtime.thread_pool_size == 10
    assert config.eventbus.kind == "inmemory"


def test_yaml_empty_document_detection() -> None:
    assert ConfigLoader._yaml_document_is_empty("")
    assert ConfigLoader._yaml_document_is_empty("# only a comment\n")
    assert ConfigLoader._yaml_document_is_empty("---\n# comment\n...")
    assert not ConfigLoader._yaml_document_is_empty("null\n")
    assert not ConfigLoader._yaml_document_is_empty("foo: 1\n")


@pytest.mark.parametrize("content", ["# only a comment\n", "---\n"])
def test_yaml_comment_only_file_uses_defaults(tmp_path: Path, content: str) -> None:
    pytest.importorskip("yaml")
    path = tmp_path / "comments.yaml"
    path.write_text(content, encoding="utf-8")

    config = ConfigLoader().load(file_path=path)

    assert config.runtime.thread_pool_size == 10


def test_explicit_null_top_level_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "null.json"
    path.write_text("null", encoding="utf-8")

    with pytest.raises(ValidationError, match="must contain a mapping"):
        ConfigLoader().load(file_path=path)


def test_unsupported_suffix_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("title = 'x'", encoding="utf-8")

    with pytest.raises(ValidationError, match="Unsupported file format"):
        ConfigLoader().load(file_path=path)


def test_no_file_path_still_applies_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PREFIX + "RUNTIME_THREAD_POOL_SIZE", "3")

    config = ConfigLoader().load(env_prefix=PREFIX)

    assert config.runtime.thread_pool_size == 3


def test_custom_env_nested_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT__TIMEOUT_MS", "250")
    monkeypatch.setenv(PREFIX + "CUSTOM_CATALOG__SKU_A__PRICE_CENTS", "999")

    config = ConfigLoader().load(env_prefix=PREFIX)

    assert config.custom == {
        "payment": {"timeout_ms": 250},
        "catalog": {"sku_a": {"price_cents": 999}},
    }


def test_custom_env_flat_key_remains_flat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT_TIMEOUT_MS", "250")

    config = ConfigLoader().load(env_prefix=PREFIX)

    assert config.custom == {"payment_timeout_ms": 250}


def test_custom_env_json_list_and_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PREFIX + "CUSTOM_CATALOG__SKUS", '["A", "B"]')
    monkeypatch.setenv(PREFIX + "CUSTOM_CATALOG__META", '{"region": "cn"}')

    config = ConfigLoader().load(env_prefix=PREFIX)

    assert config.custom == {"catalog": {"skus": ["A", "B"], "meta": {"region": "cn"}}}


def test_custom_env_zero_and_one_are_ints(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PREFIX + "CUSTOM_ENABLED", "1")
    monkeypatch.setenv(PREFIX + "CUSTOM_DISABLED", "0")

    config = ConfigLoader().load(env_prefix=PREFIX)

    assert config.custom["enabled"] == 1
    assert type(config.custom["enabled"]) is int
    assert config.custom["disabled"] == 0
    assert type(config.custom["disabled"]) is int


def test_custom_env_scalars_and_yes_no(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PREFIX + "CUSTOM_FLAG", "true")
    monkeypatch.setenv(PREFIX + "CUSTOM_RATIO", "1.5")
    monkeypatch.setenv(PREFIX + "CUSTOM_TEXT", "hello")
    monkeypatch.setenv(PREFIX + "CUSTOM_YES", "yes")

    config = ConfigLoader().load(env_prefix=PREFIX)

    assert config.custom == {
        "flag": True,
        "ratio": 1.5,
        "text": "hello",
        "yes": True,
    }


def test_custom_env_invalid_json_container_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    name = PREFIX + "CUSTOM_BAD__LIST"
    monkeypatch.setenv(name, "[1,")

    with pytest.raises(ValidationError, match=name) as info:
        ConfigLoader().load(env_prefix=PREFIX)
    assert "custom.bad.list" in str(info.value)


def test_custom_env_empty_segment_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT____TIMEOUT", "1")

    with pytest.raises(ValidationError, match="empty custom key segment"):
        ConfigLoader().load(env_prefix=PREFIX)


@pytest.mark.parametrize("scalar_first", [True, False])
def test_custom_env_ancestor_collision_is_rejected(
    monkeypatch: pytest.MonkeyPatch, scalar_first: bool
) -> None:
    if scalar_first:
        monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT", "1")
        monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT__TIMEOUT_MS", "2")
    else:
        monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT__TIMEOUT_MS", "2")
        monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT", "1")

    with pytest.raises(ValidationError, match="Conflicting custom environment"):
        ConfigLoader().load(env_prefix=PREFIX)


def test_custom_env_precedence_file_then_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_json(
        tmp_path / "app.json",
        {"custom": {"payment": {"timeout_ms": 100}}},
    )
    monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT__TIMEOUT_MS", "200")

    config = ConfigLoader().load(file_path=path, env_prefix=PREFIX)

    assert config.custom["payment"]["timeout_ms"] == 200


def test_custom_env_precedence_file_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_json(
        tmp_path / "app.json",
        {"custom": {"payment": {"timeout_ms": 100}}},
    )
    monkeypatch.setenv(PREFIX + "CUSTOM_PAYMENT__TIMEOUT_MS", "200")

    config = ConfigLoader().load(
        file_path=path,
        env_prefix=PREFIX,
        override={"custom": {"payment": {"timeout_ms": 300}}},
    )

    assert config.custom["payment"]["timeout_ms"] == 300


@pytest.mark.parametrize("custom_value", [[1], "x"])
def test_config_from_dict_rejects_non_mapping_custom(custom_value: object) -> None:
    with pytest.raises(ValidationError, match="custom config must be a mapping"):
        Config.from_dict({"custom": custom_value})


def test_config_validate_rejects_non_mapping_custom() -> None:
    config = Config(custom=[])  # type: ignore[arg-type]

    with pytest.raises(ValidationError, match="custom config must be a mapping"):
        config.validate()


def test_custom_none_defaults_to_empty_mapping() -> None:
    config = Config.from_dict({"custom": None})

    assert config.custom == {}


def test_custom_mapping_is_copied() -> None:
    source = {"custom": {"a": 1}}
    config = Config.from_dict(source)

    config.custom["b"] = 2

    assert source["custom"] == {"a": 1}


def test_runtime_int_env_keeps_int(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PREFIX + "RUNTIME_THREAD_POOL_SIZE", "1")

    config = ConfigLoader().load(env_prefix=PREFIX)

    assert config.runtime.thread_pool_size == 1
    assert type(config.runtime.thread_pool_size) is int


def test_runtime_int_env_invalid_value_has_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PREFIX + "RUNTIME_THREAD_POOL_SIZE", "many")

    with pytest.raises(ValidationError, match="runtime.thread_pool_size"):
        ConfigLoader().load(env_prefix=PREFIX)


def test_observability_int_env_keeps_int(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(PREFIX + "OBSERVABILITY_METRICS_PORT", "1")

    config = ConfigLoader().load(env_prefix=PREFIX)

    assert config.observability.metrics_port == 1
    assert type(config.observability.metrics_port) is int


def test_observability_int_env_invalid_value_has_location(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(PREFIX + "OBSERVABILITY_METRICS_PORT", "port")

    with pytest.raises(ValidationError, match="observability.metrics_port"):
        ConfigLoader().load(env_prefix=PREFIX)

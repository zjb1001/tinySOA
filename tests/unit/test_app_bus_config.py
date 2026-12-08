"""The app selects the bus by config; business settings stay unchanged."""

from __future__ import annotations

from pathlib import Path

from app.common.settings import event_bus_config_from
from tinysoa.config import Config, ConfigLoader, EventBusKind

APP_DIR = Path(__file__).resolve().parents[2] / "app"


def _load(name: str) -> Config:
    return ConfigLoader().load(
        file_path=APP_DIR / "config" / name,
        env_prefix="TINYSOA_APP_TEST_",
    )


def test_tcp_config_selects_broker_bus() -> None:
    config = _load("app.tcp.json")
    bus_config = event_bus_config_from(config)

    assert bus_config.kind is EventBusKind.TCP
    assert bus_config.option_str("host", "") == "127.0.0.1"
    assert bus_config.option_int("port", 0, minimum=1, maximum=65535) == 18765
    assert config.custom["eventbus"]["auto_start_broker"] is True


def test_business_config_is_identical_between_bus_choices() -> None:
    memory = _load("app.json")
    broker = _load("app.tcp.json")

    assert memory.custom["catalog"] == broker.custom["catalog"]
    assert memory.custom["payment"] == broker.custom["payment"]
    assert memory.client == broker.client
    assert memory.runtime == broker.runtime

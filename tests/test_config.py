from __future__ import annotations

import pytest

from restaurant_bot.config import ConfigError, load_config


def _env(monkeypatch, **overrides: str | None) -> None:
    base = {
        "DISCORD_TOKEN": "abc",
        "TZ": "Europe/Berlin",
        "SQLITE_PATH": "./data/x.db",
        "EMA_LAMBDA": "0.3",
        "WEIGHT_FLOOR": "0.05",
        "REMINDER_HOUR": "9",
        "OPENAI_API_KEY": "sk-test",
        "OPENAI_MODEL": "gpt-4.1",
        "RESTAURANT_CITY": "Hamburg, Germany",
    }
    base.update(overrides)
    for key, value in base.items():
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)


def test_valid(monkeypatch) -> None:
    _env(monkeypatch)
    cfg = load_config(load_dotenv_file=False)
    assert cfg.discord_token == "abc"
    assert cfg.tz_name == "Europe/Berlin"
    assert cfg.ema_lambda == 0.3
    assert cfg.weight_floor == 0.05
    assert cfg.openai_api_key == "sk-test"
    assert cfg.restaurant_city == "Hamburg, Germany"


def test_missing_token(monkeypatch) -> None:
    _env(monkeypatch, DISCORD_TOKEN=None)
    with pytest.raises(ConfigError):
        load_config(load_dotenv_file=False)


def test_bad_tz(monkeypatch) -> None:
    _env(monkeypatch, TZ="Mars/Olympus")
    with pytest.raises(ConfigError):
        load_config(load_dotenv_file=False)


@pytest.mark.parametrize("value", ["0", "-0.1", "1.5", "abc"])
def test_bad_lambda(monkeypatch, value: str) -> None:
    _env(monkeypatch, EMA_LAMBDA=value)
    with pytest.raises(ConfigError):
        load_config(load_dotenv_file=False)


def test_bad_floor(monkeypatch) -> None:
    _env(monkeypatch, WEIGHT_FLOOR="0")
    with pytest.raises(ConfigError):
        load_config(load_dotenv_file=False)


@pytest.mark.parametrize("value", ["-1", "24", "9.5", "abc"])
def test_bad_reminder_hour(monkeypatch, value: str) -> None:
    _env(monkeypatch, REMINDER_HOUR=value)
    with pytest.raises(ConfigError):
        load_config(load_dotenv_file=False)


def test_defaults_applied(monkeypatch) -> None:
    _env(
        monkeypatch,
        TZ=None,
        SQLITE_PATH=None,
        EMA_LAMBDA=None,
        WEIGHT_FLOOR=None,
        REMINDER_HOUR=None,
        OPENAI_MODEL=None,
    )
    cfg = load_config(load_dotenv_file=False)
    assert cfg.tz_name == "Europe/Berlin"
    assert cfg.sqlite_path == "./data/restaurants.db"
    assert cfg.ema_lambda == 0.3
    assert cfg.weight_floor == 0.05
    assert cfg.reminder_hour == 9
    assert cfg.openai_model == "gpt-4.1"


def test_missing_openai_key(monkeypatch) -> None:
    _env(monkeypatch, OPENAI_API_KEY=None)
    with pytest.raises(ConfigError):
        load_config(load_dotenv_file=False)


def test_missing_restaurant_city(monkeypatch) -> None:
    _env(monkeypatch, RESTAURANT_CITY=None)
    with pytest.raises(ConfigError):
        load_config(load_dotenv_file=False)

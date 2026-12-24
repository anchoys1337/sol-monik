"""Настройки: файл читается, опечатки ловятся, секреты берутся из окружения и попадают в список на вымарывание."""

from __future__ import annotations

import pytest

from monitor.settings import SettingsError
from solmon.settings import CONFIG, load_config, load_settings


def test_shipped_config_is_valid():
    config = load_config()
    assert config.inscriptions.levels == [15, 50] and config.blocks.every == 40
    assert (config.mints.min_mints, config.mints.min_minters) == (50, 10)
    assert (config.launches.min_supply, config.launches.min_phases) == (300, 2)


def test_typo_is_an_error(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(CONFIG.read_text(encoding="utf-8").replace("min_minters", "min_mintres"), encoding="utf-8")
    with pytest.raises(SettingsError, match="min_mintres"):
        load_config(path)


def test_own_node_goes_first_and_is_secret(monkeypatch):
    monkeypatch.setenv("SOLMON_RPC_HTTP", "https://node.example/key-SECRET")
    monkeypatch.setenv("SOLMON_DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1/TOKEN")
    settings = load_settings()
    assert settings.config.rpc.http[0] == "https://node.example/key-SECRET"
    assert len(settings.config.rpc.http) == 3
    assert settings.webhook in settings.secrets and settings.config.rpc.http[0] in settings.secrets


def test_env_file_is_not_read_unless_asked(tmp_path, monkeypatch):
    monkeypatch.delenv("SOLMON_DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("SOLMON_DISCORD_WEBHOOK_URL=https://hook\n", encoding="utf-8")
    assert load_settings().webhook is None
    assert load_settings(env_file=tmp_path / ".env").webhook == "https://hook"

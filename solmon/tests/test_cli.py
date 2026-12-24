"""Запуск из командной строки: пробный режим не трогает ни .env, ни Discord."""

from __future__ import annotations

import pytest

from solmon.cli import example_alert, parser, send_test, settings_for
from solmon.settings import Settings, load_config
from solmon.tests.test_runner import Discord


def test_dry_run_ignores_the_webhook_and_the_env_file(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("SOLMON_DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/1/FILE\n", encoding="utf-8")
    monkeypatch.setenv("SOLMON_DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/1/VAR")
    monkeypatch.chdir(tmp_path)
    settings = settings_for(parser().parse_args(["run", "--dry"]))
    assert settings.webhook is None and settings.config.db.endswith("solmon-dry.db")


def test_real_run_reads_the_env_file(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("SOLMON_DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/1/FILE\n"
                                   "DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/2/EVM\n", encoding="utf-8")
    monkeypatch.delenv("SOLMON_DISCORD_WEBHOOK_URL", raising=False)
    monkeypatch.chdir(tmp_path)
    settings = settings_for(parser().parse_args(["run"]))
    assert settings.webhook == "https://discord.com/api/webhooks/1/FILE" and settings.secrets == [settings.webhook]


@pytest.fixture
async def discord():
    server = await Discord().start()
    yield server
    await server.server.close()


async def test_test_alert_sends_one_example_card(discord, session):
    config = load_config()
    config.alerts.push_text_sec = None
    assert await send_test(Settings(config=config, webhook=discord.url, secrets=[]), session)
    [message] = discord.sent
    embed = message["embeds"][0]
    assert (embed["author"]["name"], embed["title"]) == ("Проверка канала · Solana", "Канал подключён")


async def test_test_alert_without_a_webhook_says_so(session, capsys):
    assert not await send_test(Settings(config=load_config()), session)
    assert "SOLMON_DISCORD_WEBHOOK_URL" in capsys.readouterr().out


def test_example_cannot_be_taken_for_a_mint():
    """23.12.2026 проверочная карточка повторяла анонс AIRC-20 («минтов ещё нет» и сайт), и её приняли за настоящую."""
    card = example_alert().card
    assert card.text() == ["Это проверка связи, а не минт. Настоящие карточки придут сюда сами."]
    assert not card.buttons and card.url is None

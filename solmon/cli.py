"""python -m solmon run — монитор; run --dry — пробный запуск: без .env и без Discord, карточки только в лог;
test-alert — одна карточка в канал, чтобы проверить вебхук."""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
import time

import aiohttp

from monitor.alerts.cards import line
from monitor.alerts.sinks.base import SinkError
from monitor.alerts.sinks.discord import DiscordSink
from monitor.logging_setup import setup_logging
from monitor.models import Alert, Card
from monitor.settings import DiscordConfig, SettingsError
from solmon.cards import EXPLORER
from solmon.engine import CHAIN, LAUNCH
from solmon.runner import Runner
from solmon.settings import CONFIG, Settings, load_settings
from solmon.store import SolStore


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="python -m solmon", description=__doc__)
    root.add_argument("--config", default=str(CONFIG))
    root.add_argument("--log-level", default="INFO")
    commands = root.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="запустить монитор")
    run.add_argument("--dry", action="store_true", help="без .env и без Discord: карточки только в лог")
    run.add_argument("--minutes", type=float, help="остановиться через столько минут")
    commands.add_parser("test-alert", help="отправить в канал одну проверочную карточку")
    return root


def settings_for(args: argparse.Namespace) -> Settings:
    dry = getattr(args, "dry", False)
    settings = load_settings(args.config, env_file=None if dry else ".env")
    if dry:                                     # и отдельная база: пробные алерты не должны глушить настоящие
        settings.webhook = None
        settings.config.db = settings.config.db.removesuffix(".db") + "-dry.db"
    return settings


def example_alert() -> Alert:
    """Ничего похожего на минт: карточку с настоящим тикером 23.12.2026 приняли за настоящую."""
    now = int(time.time())
    card = Card(kind="проверка канала", title="Канал подключён",
                lines=[line("Это проверка связи, а не минт. Настоящие карточки придут сюда сами.")])
    return Alert(chain=CHAIN, signal=LAUNCH, contract="", bucket_start=now, created_at=now, card=card)


async def send_test(settings: Settings, session: aiohttp.ClientSession) -> bool:
    if not settings.webhook:
        print("Вебхук не задан: впишите в .env строку SOLMON_DISCORD_WEBHOOK_URL=…")
        return False
    alerts = settings.config.alerts
    sink = DiscordSink(DiscordConfig(webhook_url=settings.webhook), lambda _chain: EXPLORER, session, alerts.colors,
                       networks={CHAIN: "Solana"}, push_text_sec=alerts.push_text_sec)
    try:
        await sink.send(example_alert())
    except SinkError as exc:                    # адреса вебхука в тексте нет
        print(f"Не доставлено: {exc}")
        return False
    finally:
        await sink.close()
    print("Проверочная карточка доставлена")
    return True


async def run_monitor(settings: Settings, minutes: float | None = None) -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in ("SIGINT", "SIGTERM"):
        try:
            loop.add_signal_handler(getattr(signal, name), stop.set)
        except NotImplementedError:             # Windows: Ctrl+C придёт исключением KeyboardInterrupt
            pass
    if minutes:
        loop.call_later(minutes * 60, stop.set)
    store = await SolStore.open(settings.config.db)
    try:
        async with aiohttp.ClientSession() as session:
            await (await Runner.open(settings, store, session)).run(stop)
    finally:
        await store.close()


async def _test_alert(settings: Settings) -> bool:
    async with aiohttp.ClientSession() as session:
        return await send_test(settings, session)


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        settings = settings_for(args)
    except SettingsError as exc:
        print(f"Ошибка настроек: {exc}", file=sys.stderr)
        return 2
    setup_logging(args.log_level, settings.secrets)
    if args.command == "test-alert":
        return 0 if asyncio.run(_test_alert(settings)) else 1
    try:
        asyncio.run(run_monitor(settings, args.minutes))
    except SettingsError as exc:
        print(f"Ошибка настроек: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        logging.getLogger("solmon").info("остановлен")
    return 0

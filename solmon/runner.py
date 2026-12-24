"""Процесс монитора: что и как часто спрашивать у сети и куда отдавать алерты.

Шесть независимых задач: обход деплоев, опрос программ с инскрипциями, выборка блоков, подписка на коллекции Core,
старты LaunchMyNFT и очередь алертов. Сбой одной остальных не касается.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

import aiohttp

from monitor.alerts.live import LiveCards
from monitor.alerts.pipeline import AlertPipeline, SinkWorker
from monitor.alerts.sinks.discord import DiscordSink
from monitor.drops import DropLog
from monitor.logging_setup import redactor
from monitor.models import Alert
from monitor.settings import DiscordConfig
from solmon.cards import EXPLORER
from solmon.engine import ACTIVITY, CHAIN, GAS, MINT, SALE, Engine
from solmon.feed import CoreFeed
from solmon.inspector import Inspector
from solmon.launchpad import LaunchMyNft
from solmon.metadata import MetadataReader
from solmon.registry import ProgramRegistry
from solmon.rpc import RpcFailed, SolanaRpc
from solmon.sampler import BlockSampler, Head
from solmon.settings import Settings
from solmon.store import SolStore
from solmon.volt import Volt

log = logging.getLogger("solmon.runner")

LIVE_SIGNALS = frozenset({MINT, ACTIVITY, GAS, SALE})      # у инскрипций каждая ступень — новость, их не правят
STATS_SEC = 3600
CLEANUP_SEC = 3600
FLUSH_SEC = 60
DROPS_KEEP_SEC = 14 * 86400
FAILED_PAUSE_SEC = 5
DRAIN_SEC = 20                                  # сколько остановка ждёт проверку уже найденных алертов


async def forever(name: str, seconds: float, step: Callable[[], Awaitable[None]], *, at_once: bool = True,
                  clock: Callable[[], float] = time.monotonic,
                  sleep: Callable[[float], Awaitable[None]] = asyncio.sleep) -> None:
    """Повторять шаг раз в seconds. Неудача шага — запись в лог и пауза, а не остановка."""
    if not at_once:
        await sleep(seconds)
    while True:
        started, pause = clock(), seconds
        try:
            await step()
        except RpcFailed as exc:
            log.warning("%s: %s", name, exc)
            pause = max(seconds, FAILED_PAUSE_SEC)
        except Exception:  # noqa: BLE001
            log.exception("%s: неожиданная ошибка", name)
            pause = max(seconds, FAILED_PAUSE_SEC)
        await sleep(max(0.0, pause - (clock() - started)))


class Runner:
    def __init__(self, settings: Settings, store: SolStore, session: aiohttp.ClientSession,
                 last_sent: dict[tuple[str, str, str], float] | None = None):
        self.settings, self.store = settings, store
        config = settings.config
        self.rpc = SolanaRpc(session, config.rpc.http, limits=config.rpc.limits, timeout_sec=config.rpc.timeout_sec)
        self.drops = DropLog(store.drops)
        self.pipeline = self._pipeline(session, last_sent or {})
        registry = ProgramRegistry(self.rpc, store, horizon_days=config.deploys.horizon_days)
        inspector = Inspector(self.rpc, registry, Volt(session), MetadataReader(session), store, config,
                              LaunchMyNft(session))
        self.engine = Engine(config=config, rpc=self.rpc, store=store, registry=registry, inspector=inspector,
                             pipeline=self.pipeline)
        self.head = Head(self.rpc)
        self.feed = CoreFeed(session, config.rpc.ws, on_open=self.engine.on_feed_open,
                             on_collection=self.engine.on_collection)
        self._blocks = BlockSampler(self.rpc, self.head, every=config.blocks.every, max_lag=config.blocks.max_lag_slots,
                                    on_block=self.engine.on_block)
        self._reported: tuple[int, float] = (0, 0.0)

    @classmethod
    async def open(cls, settings: Settings, store: SolStore, session: aiohttp.ClientSession) -> "Runner":
        """С памятью о прошлых отправках и рассказанных волнах: перезапуск не должен повторять сообщения."""
        runner = cls(settings, store, session, await store.alerts.last_sent())
        await runner.engine.start()
        return runner

    def _pipeline(self, session: aiohttp.ClientSession, last_sent: dict[tuple[str, str, str], float]) -> AlertPipeline:
        alerts, workers = self.settings.config.alerts, []
        if self.settings.webhook:
            sink = DiscordSink(DiscordConfig(webhook_url=self.settings.webhook), lambda _chain: EXPLORER, session,
                               alerts.colors, networks={CHAIN: "Solana"}, push_text_sec=alerts.push_text_sec,
                               live=LiveCards(self.store.live_cards, LIVE_SIGNALS, alerts.revive_after_sec))
            workers.append(SinkWorker(sink, max_attempts=alerts.max_attempts, min_interval_sec=alerts.min_interval_sec,
                                      redact=redactor(self.settings.secrets)))
        return AlertPipeline(workers, cooldown_sec=alerts.cooldown_sec, last_sent=last_sent,
                             repeat_cooldown_sec=alerts.repeat_cooldown_sec,
                             suppress_cooldown_sec=alerts.suppress_cooldown_sec, on_accepted=self._accept,
                             repeat_window_sec=alerts.repeat_window_sec, cooldown_overrides=alerts.cooldown_overrides,
                             repeat_count=self.store.alerts.count_since, on_dropped=self.drops.add_alert,
                             on_delivered=self.store.alerts.set_delivery)

    async def _accept(self, alert: Alert) -> None:
        if alert.card is not None:
            numbers = " · ".join(f"{name} {value}" for name, value in alert.card.numbers.items())
            log.info("карточка: %s | %s", alert.card.kind, " | ".join(
                part for part in (alert.card.title, *alert.card.text(), numbers) if part))
        await self.store.alerts.record(alert)

    async def run(self, stop: asyncio.Event) -> None:
        config = self.settings.config
        await self.rpc.check_network()
        await self.pipeline.start()
        log.info("запуск: узлов RPC %d, узлов подписки %d, Discord %s", len(config.rpc.http), len(config.rpc.ws),
                 "подключён" if self.settings.webhook else "не задан — карточки только в лог")
        jobs = {
            "обход деплоев": forever("обход деплоев", config.deploys.scan_sec, self._scan),
            "выборка блоков": forever("выборка блоков", 0, self._blocks.step),
            "счётчики запросов": forever("счётчики запросов", STATS_SEC, self._stats, at_once=False),
            "чистка базы": forever("чистка базы", CLEANUP_SEC, self.cleanup, at_once=False),
            "журнал отброшенных": forever("журнал отброшенных", FLUSH_SEC, self._flush),
        }
        if config.inscriptions.enabled:
            jobs["опрос инскрипций"] = forever("опрос инскрипций", config.inscriptions.poll_sec,
                                               self.engine.poll_inscriptions)
        if config.mints.enabled:
            jobs["подписка на Core"] = self.feed.run()
        if config.launches.enabled:
            jobs["старты LaunchMyNFT"] = forever("старты LaunchMyNFT", config.launches.scan_sec, self.engine.scan_launches)
        tasks = [asyncio.create_task(job, name=name) for name, job in jobs.items()]
        sender = asyncio.create_task(self.engine.run_alerts(), name="алерты")
        try:
            await stop.wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
            try:
                await asyncio.wait_for(self.engine.drain(), DRAIN_SEC)
            except TimeoutError:
                log.warning("остановка: найденные алерты не дождались проверки за %d с", DRAIN_SEC)
            await self.pipeline.stop()
            await self.drops.flush()
            log.info("остановка: запросов %d, JSON %.0f МБ; %s", *self._spent(), self._report())

    async def _scan(self) -> None:
        await self.engine.scan_deploys(await self.head.slot())

    async def _flush(self) -> None:
        await self.drops.flush()

    def _spent(self) -> tuple[int, float]:
        """С запуска: запросов и мегабайт JSON. По сети ответы идут сжатыми, блок — примерно вчетверо меньше."""
        return sum(self.rpc.counts.values()), self.rpc.bytes / 1e6

    def _report(self) -> str:
        methods = ", ".join(f"{name} {count}" for name, count in self.rpc.counts.most_common())
        return (f"с запуска: {methods or 'запросов нет'}; подписка открывалась {self.feed.opened} раз, уведомлений "
                f"{self.feed.updates}; {self.engine.state}")

    async def _stats(self) -> None:
        spent, before = self._spent(), self._reported
        self._reported = spent
        log.info("за час: запросов %d, JSON %.0f МБ; %s", spent[0] - before[0], spent[1] - before[1], self._report())

    async def cleanup(self) -> None:
        await self.drops.flush()
        now = time.time()
        await self.store.drops.delete_older_than(now - DROPS_KEEP_SEC)
        await self.store.live_cards.delete_older_than(now - 2 * self.settings.config.alerts.revive_after_sec)

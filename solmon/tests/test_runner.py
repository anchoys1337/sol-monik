"""Процесс целиком: поддельные узел, подписка и Discord. Настоящий канал тесты не трогают."""

from __future__ import annotations

import asyncio
import gzip
import logging
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from monitor.models import Alert, Card
from solmon.runner import Runner, forever
from solmon.settings import Settings, load_config
from solmon.store import SolStore
from solmon.tests.conftest import FIXTURES
from solmon.tests.fakes import FakeClock, FakeFeed
from solmon.tests.test_registry import AIRC, AIRC_DATA, Chain

COLLECTION = "36QPLjo8EtXBcMwhZQ1dz458dTUzvBYHeXQDj7Pr5GNx"


class Discord:
    """Вебхук, который помнит, что ему прислали."""

    def __init__(self):
        self.sent, self.edited, self.server = [], [], None

    async def start(self):
        app = web.Application()
        app.router.add_post("/api/webhooks/1/TOKEN", self._post)
        app.router.add_patch("/api/webhooks/1/TOKEN/messages/{id}", self._patch)
        self.server = TestServer(app)
        await self.server.start_server()
        return self

    @property
    def url(self):
        return str(self.server.make_url("/api/webhooks/1/TOKEN"))

    async def _post(self, request):
        self.sent.append(await request.json())
        return web.json_response({"id": str(len(self.sent))})

    async def _patch(self, request):
        self.edited.append((request.match_info["id"], await request.json()))
        return web.json_response({"id": request.match_info["id"]})


@pytest.fixture
async def discord():
    server = await Discord().start()
    yield server
    await server.server.close()


@pytest.fixture
async def store():
    opened = await SolStore.open("sqlite:///:memory:")
    yield opened
    await opened.close()


def alert(signal="mint_nft", minted=30, stage=0):
    return Alert(chain="solana", signal=signal, contract=COLLECTION, bucket_start=0, value=30, created_at=int(time.time()),
                 card=Card(kind="минт NFT", title=f"STICKVERSE — {minted} из 555", stage=stage))


@pytest.fixture
async def runner(nodes, session, store, discord):
    """Собранный процесс на поддельном узле: await runner(webhook=True)."""
    node = await nodes()

    async def make(*, webhook=True, feed_url="ws://127.0.0.1:1"):
        config = load_config()
        config.rpc.http, config.rpc.ws, config.alerts.min_interval_sec = [node.url], [feed_url], 0
        config.alerts.push_text_sec, config.deploys.horizon_days = None, 0.1       # полный обход — 86 запросов под лимитом
        url = discord.url if webhook else None
        return await Runner.open(Settings(config=config, webhook=url, secrets=[url] if url else []), store, session)

    make.node = node
    return make


async def test_alert_reaches_the_channel_as_a_solana_card(runner, discord):
    process = await runner()
    await process.pipeline.start()
    await asyncio.gather(*(await process.pipeline.submit(alert())).values())
    await process.pipeline.stop()
    [message] = discord.sent
    assert message["embeds"][0]["author"]["name"].endswith("· Solana")
    assert message["embeds"][0]["color"] == process.settings.config.alerts.colors["mint_nft"]


@pytest.mark.parametrize("signal", ["mint_nft", "program_activity", "gas_spike", "identical_deposits"])
async def test_repeated_mint_edits_the_same_message(runner, discord, signal):
    process = await runner()
    process.pipeline.policy.set_page(signal, 0)
    await process.pipeline.start()
    for minted in (30, 120):
        await asyncio.gather(*(await process.pipeline.submit(alert(signal, minted=minted))).values())
    await asyncio.gather(*(await process.pipeline.submit(alert(signal, minted=520, stage=1))).values())
    await process.pipeline.stop()
    assert len(discord.sent) == 2 and [message_id for message_id, _ in discord.edited] == ["1"]


async def test_without_a_webhook_nothing_is_sent_but_the_card_is_logged(runner, discord, caplog):
    caplog.set_level(logging.INFO)
    process = await runner(webhook=False)
    assert process.pipeline.sink_names == []
    await process.pipeline.submit(alert())
    assert discord.sent == [] and "STICKVERSE — 30 из 555" in caplog.text


async def test_cooldown_survives_a_restart(runner, discord):
    for _ in range(2):
        process = await runner()
        await process.pipeline.start()
        await process.pipeline.submit(alert())
        await process.pipeline.stop()
    assert len(discord.sent) == 1 and discord.edited == []      # второй раз не ушло ничего, даже правка карточки


async def test_whole_process_finds_a_program_and_stops_cleanly(runner, discord, caplog):
    """Обход деплоев → байткод → анонс в канале, пока блоки пусты, а подписка рвётся."""
    caplog.set_level(logging.DEBUG)
    slot = 484_300_000
    chain = Chain(runner.node)
    chain.deploy(AIRC_DATA, AIRC, slot - 900, gzip.decompress((FIXTURES / "airc_bytecode.bin.gz").read_bytes()))
    runner.node.methods.update(getGenesisHash=lambda: "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d",
                               getSlot=lambda _config: slot,
                               getBlock=lambda _slot, _config: {"blockTime": int(time.time()), "transactions": []})
    feed = await FakeFeed(["close"], ["close"]).start()
    process, stop = await runner(feed_url=feed.url), asyncio.Event()
    task = asyncio.create_task(process.run(stop))
    for _ in range(100):
        if discord.sent:
            break
        await asyncio.sleep(0.05)
    stop.set()
    await asyncio.wait_for(task, 10)
    await feed.stop()
    assert discord.sent[0]["embeds"][0]["title"].startswith("airc-20 airc — программа готова")
    ours = " ".join(r.getMessage() for r in caplog.records if r.name.split(".")[0] in ("solmon", "monitor"))
    assert "запуск:" in ours and "TOKEN" not in ours and "SECRET" not in ours
    assert "остановка: запросов" in ours and "getProgramAccounts" in ours      # расход виден и после короткого запуска


async def test_failed_step_does_not_stop_the_loop():
    clock, calls = FakeClock(), []

    async def step():
        calls.append(clock.now)
        if len(calls) == 1:
            raise RuntimeError("сбой")
        if len(calls) == 3:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await forever("шаг", 60, step, clock=clock, sleep=clock.sleep)
    assert calls == [1000, 1060, 1120]


async def test_hourly_steps_wait_for_their_first_hour():
    """Сводка на старте состояла бы из нулей."""
    clock, calls = FakeClock(), []

    async def step():
        calls.append(clock.now)
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await forever("сводка", 3600, step, at_once=False, clock=clock, sleep=clock.sleep)
    assert calls == [4600]


async def test_loop_without_a_pause_does_not_hammer_a_refusing_node():
    clock, calls = FakeClock(), []

    async def step():
        calls.append(clock.now)
        if len(calls) == 3:
            raise asyncio.CancelledError
        raise RuntimeError("отказ сразу")

    with pytest.raises(asyncio.CancelledError):
        await forever("шаг", 0, step, clock=clock, sleep=clock.sleep)
    assert calls == [1000, 1005, 1010]


async def test_old_rows_are_removed(runner, store):
    process = await runner(webhook=False)
    process.drops.add("solana", COLLECTION, "mint_nft", "suppressed", "минтов нет", now=1000)
    process.drops.add("solana", COLLECTION, "mint_nft", "suppressed", "минтов нет", now=time.time())
    await process.cleanup()
    rows = await store.db.fetchall("SELECT * FROM alert_drops")
    assert len(rows) == 1

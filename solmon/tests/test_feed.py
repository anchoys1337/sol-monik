"""Подписка на коллекции Core: публичные узлы рвут её, отказывают и зависают — счётчики должны это пережить."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from solmon.base58 import b58encode
from solmon.feed import CoreFeed
from solmon.fingerprint import CORE
from solmon.tests.conftest import FIXTURES
from solmon.tests.fakes import FakeClock, FakeFeed

STICKVERSE = "36QPLjo8EtXBcMwhZQ1dz458dTUzvBYHeXQDj7Pr5GNx"
CONFIRMED = {"jsonrpc": "2.0", "id": 1, "result": 77}


def update(address=STICKVERSE, data=None):
    data = data or json.loads((FIXTURES / "core_accounts.json").read_text(encoding="utf-8"))["collection"]["data"]
    return {"jsonrpc": "2.0", "method": "programNotification", "params": {"subscription": 77, "result": {
        "context": {"slot": 5}, "value": {"pubkey": address, "account": {"data": [data, "base64"], "owner": CORE}}}}}


@pytest.fixture
async def run(session):
    """Запускает подписку на поддельных узлах, пока не наберётся событий: await run(узлы, сколько)."""
    started, tasks = [], []

    async def start(*scripts_by_node, until, **options):
        seen, done = [], asyncio.Event()

        def note(*event):
            seen.append(event)
            if until(seen):
                done.set()

        for scripts in scripts_by_node:
            started.append(await FakeFeed(*scripts).start())
        clock = FakeClock()
        feed = CoreFeed(session, [node.url for node in started], on_open=lambda ts: note("open", ts),
                        on_collection=lambda ts, address, found: note("collection", ts, address, found), clock=clock,
                        sleep=clock.sleep, **options)
        tasks.append(asyncio.create_task(feed.run()))
        await asyncio.wait_for(done.wait(), 5)
        return seen, clock

    start.nodes = started
    yield start
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    for node in started:
        await node.stop()


def updates(n):
    return lambda seen: sum(event[0] == "collection" for event in seen) >= n


async def test_subscribes_to_core_collections_and_reads_the_counter(run):
    seen, _ = await run([[CONFIRMED, update()]], until=updates(1))
    assert [event[0] for event in seen] == ["open", "collection"]
    _, _, address, found = seen[1]
    assert address == STICKVERSE and (found.name, found.minted) == ("STICKVERSE", 307)
    asked = run.nodes[0].subscribed[0]
    assert asked["method"] == "programSubscribe" and asked["params"][0] == CORE
    assert asked["params"][1]["filters"] == [{"memcmp": {"offset": 0, "bytes": b58encode(bytes([5]))}}]


async def test_reconnects_when_the_node_drops_the_connection(run):
    """api.mainnet-beta рвёт подписку каждые 10–40 секунд. Об открытии заново счётчики узнают отдельно."""
    seen, _ = await run([[CONFIRMED, update(), "close"], [CONFIRMED, update()]], until=updates(2))
    assert [event[0] for event in seen] == ["open", "collection", "open", "collection"]


async def test_subscription_error_inside_the_stream_means_reconnect(run):
    """PublicNode присылает params без result, когда подписка умерла, а соединение держит открытым."""
    dead = {"jsonrpc": "2.0", "method": "programNotification", "params": {"subscription": 77, "error": {"code": -32000}}}
    seen, _ = await run([[CONFIRMED, dead], [CONFIRMED, update()]], until=updates(1))
    assert [event[0] for event in seen] == ["open", "open", "collection"]


async def test_refused_subscription_goes_to_the_next_node(run):
    refused = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32005, "message": "too many"}}
    seen, _ = await run([[refused]], [[CONFIRMED, update()]], until=updates(1))
    assert [event[0] for event in seen] == ["open", "collection"]
    assert [node.opened for node in run.nodes] == [1, 1]


async def test_hanging_handshake_does_not_stop_the_feed(run):
    seen, _ = await run([["hang"]], [[CONFIRMED, update()]], until=updates(1), connect_sec=0.2)
    assert seen[-1][0] == "collection"


async def test_silence_means_reconnect(run):
    """Живое соединение без уведомлений: пинги ходят, а подписки нет."""
    seen, _ = await run([[CONFIRMED], [CONFIRMED, update()]], until=updates(1), silence_sec=0.2)
    assert [event[0] for event in seen] == ["open", "open", "collection"]


async def test_garbage_is_skipped(run):
    broken = update(data="AAAA")
    empty = {"jsonrpc": "2.0", "method": "programNotification", "params": {"result": {"value": None}}}
    seen, _ = await run([[CONFIRMED, "не json", "[1]", broken, empty, update()]], until=updates(1))
    assert [event[0] for event in seen] == ["open", "collection"] and run.nodes[0].opened == 1


async def test_address_of_the_node_stays_out_of_the_log(run, caplog):
    caplog.set_level(logging.DEBUG)
    await run([["close"], [CONFIRMED, update()]], until=updates(1))
    assert "SECRET" not in "\n".join(record.getMessage() for record in caplog.records if record.name.startswith("solmon"))


async def test_pause_grows_while_nodes_refuse(run):
    _, clock = await run([["close"], ["close"], ["close"], [CONFIRMED, update()]], until=updates(1))
    assert clock.slept == sorted(clock.slept) and clock.slept[0] < clock.slept[-1] <= 60

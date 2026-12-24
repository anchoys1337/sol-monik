from __future__ import annotations

import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).with_name("fixtures")


@pytest.fixture(scope="session")
def raw_txs() -> dict:
    """Настоящие транзакции mainnet за 22.12.2026, вырезанные из блоков: {имя: {slot, blockTime, tx}}."""
    return json.loads((FIXTURES / "txs.json").read_text(encoding="utf-8"))


@pytest.fixture
async def nodes():
    """Фабрика поддельных узлов: await nodes() — ещё один."""
    from solmon.tests.fakes import FakeNode

    started: list[FakeNode] = []

    async def start() -> FakeNode:
        started.append(await FakeNode().start())
        return started[-1]

    yield start
    for node in started:
        await node.server.close()


@pytest.fixture
async def session():
    import aiohttp

    async with aiohttp.ClientSession() as opened:
        yield opened

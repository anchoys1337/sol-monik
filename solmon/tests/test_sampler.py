"""Выборка блоков: каждый N-й слот вслед за головой сети, без запроса номера слота на каждый блок."""

from __future__ import annotations

import pytest

from solmon.registry import SLOTS_PER_SEC
from solmon.rpc import SolanaRpc
from solmon.sampler import BlockSampler, Head
from solmon.tests.fakes import FakeClock, NodeError

START = 1_000_020
FIRST = 999_960                         # последний кратный сорока, который к началу точно готов


@pytest.fixture
async def chain(nodes, session):
    """Сеть, которая идёт вместе с поддельными часами: слот растёт на 4.61 в секунду."""
    class Chain:
        def __init__(self, node):
            self.node, self.clock, self.speed = node, FakeClock(0.0), 1.0
            self.rpc = SolanaRpc(session, [node.url], clock=self.clock, sleep=self.clock.sleep)
            self.broken, self.skipped, self.read, self.late = set(), set(), [], []
            node.methods.update(getSlot=lambda _config: self.slot, getBlock=self._block)

        @property
        def slot(self):
            return START + int(self.clock.now * SLOTS_PER_SEC * self.speed)

        def _block(self, slot, _config):
            if slot > self.slot:
                self.late.append(slot)
                raise NodeError(-32004, "ещё нет")
            if slot in self.broken:
                raise NodeError(-32603)
            if slot in self.skipped:
                raise NodeError(-32007)
            return {"blockTime": 1, "transactions": []}

        def sampler(self, *, max_lag=1200, on_block=None):
            async def note(block):
                self.read.append(block.slot)

            head = Head(self.rpc, clock=self.clock)
            return BlockSampler(self.rpc, head, every=40, max_lag=max_lag, on_block=on_block or note, sleep=self.clock.sleep)

        async def go(self, sampler, blocks):
            while len(self.read) < blocks:
                await sampler.step()

    return Chain(await nodes())


async def test_reads_every_fortieth_block(chain):
    await chain.go(chain.sampler(), 5)
    assert chain.read == [FIRST + 40 * i for i in range(5)]
    assert chain.late == []                                 # блок спрашивают, когда он уже есть


async def test_slot_number_is_estimated_between_rare_requests(chain):
    await chain.go(chain.sampler(), 60)                     # 60 блоков — 520 секунд
    assert chain.node.count("getSlot") <= 6


async def test_slower_network_does_not_break_the_sampling(chain):
    chain.speed = 0.93
    await chain.go(chain.sampler(), 60)
    assert chain.read == [FIRST + 40 * i for i in range(60)] and chain.late == []


async def test_skipped_slot_is_replaced_by_its_neighbour(chain):
    """Пропущенный лидером слот — не дыра в выборке: берётся следующий за ним."""
    chain.skipped = {FIRST + 40, FIRST + 41}
    await chain.go(chain.sampler(), 3)
    assert chain.read == [FIRST, FIRST + 42, FIRST + 80]


async def test_unreadable_block_is_passed(chain):
    chain.broken = {FIRST + 40}
    await chain.go(chain.sampler(), 3)
    assert chain.read == [FIRST, FIRST + 80, FIRST + 120]


async def test_big_lag_jumps_to_the_head(chain):
    """Узел не отвечал десять минут. Догонять 70 блоков поздно: алерт нужен о том, что сейчас."""
    sampler = chain.sampler(max_lag=1200)
    await chain.go(sampler, 1)
    chain.clock.now += 600
    await chain.go(sampler, 2)
    assert chain.slot - chain.read[-1] < 90

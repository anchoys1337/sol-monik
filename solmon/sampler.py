"""Каждый N-й блок вслед за головой сети: страховка от программ, которых байткод не выдал."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Awaitable, Callable

from solmon.registry import SLOTS_PER_SEC, SlotClock
from solmon.rpc import Block, RpcFailed, SolanaRpc

log = logging.getLogger("solmon.sampler")

SYNC_SEC = 120
MARGIN = 45                             # слотов: на столько оценка уходит за две минуты, если темп сбился на 8%
NEIGHBOURS = 3                          # слот пропущен лидером — берётся следующий, но не бесконечно


class Head:
    """Номер последнего слота. Темп сети ровный, поэтому запрос — раз в две минуты, а между ними оценка."""

    def __init__(self, rpc: SolanaRpc, *, clock: Callable[[], float] = time.time, sync_sec: float = SYNC_SEC):
        self._rpc, self._clock, self._sync = rpc, clock, sync_sec
        self._known: tuple[int, float] | None = None

    async def slot(self) -> int:
        if self._known is None or self._clock() - self._known[1] >= self._sync:
            self._known = await self._rpc.slot(), self._clock()
        slot, at = self._known
        return slot + int((self._clock() - at) * SLOTS_PER_SEC)

    async def clock(self) -> SlotClock:
        return SlotClock(await self.slot(), int(self._clock()))


class BlockSampler:
    def __init__(self, rpc: SolanaRpc, head: Head, *, every: int, max_lag: int,
                 on_block: Callable[[Block], Awaitable[None]],
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        self._rpc, self._head, self._every, self._max_lag = rpc, head, every, max_lag
        self._on_block, self._sleep = on_block, sleep
        self._next: int | None = None

    async def step(self) -> None:
        """Один блок выборки или ожидание, пока он появится."""
        head = await self._head.slot()
        if self._next is None or head - self._next > self._max_lag:
            if self._next is not None:
                log.warning("выборка блоков отстала на %d слотов, прыжок к голове", head - self._next)
            self._next = (head - MARGIN) // self._every * self._every
        early = self._next + MARGIN - head
        if early > 0:
            await self._sleep(early / SLOTS_PER_SEC)
            return
        slot, self._next = self._next, self._next + self._every
        block = await self._read(slot)
        if block is not None:
            await self._on_block(block)

    async def _read(self, slot: int) -> Block | None:
        for neighbour in range(slot, slot + NEIGHBOURS):
            try:
                block = await self._rpc.block(neighbour)
            except RpcFailed as exc:
                log.warning("блок %d не прочитан: %s", neighbour, exc)
                return None
            if block is not None:
                return block
        return None

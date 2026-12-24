"""Минты NFT по счётчикам коллекций Metaplex Core.

Подписка присылает счёт коллекции на каждый минт, в нём — точное число заминченных. Всплеск — от min_mints штук за
окно, а у старой коллекции — ещё и в ratio раз больше собственной нормы: Sorare и Phygitals минтят весь день одним
темпом, это работа сервиса. Сколько за штуками людей, счётчик не говорит — это проверяется потом, запросом.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from monitor.alerts.pipeline import SuppressAlert
from solmon.core_nft import CoreCollection

HISTORY_SEC = 86400
FRESH_SHARE = 0.05                      # за окно заминчено столько от всего выпуска — коллекция новая


class Airdrop(SuppressAlert):
    """Штуки разослал один кошелёк на чужие адреса."""

    def __init__(self, reason: str, payer: str):
        super().__init__(reason)
        self.payer = payer


@dataclass(frozen=True)
class MintBurst:
    address: str
    collection: CoreCollection
    minted_in_window: int
    window_start: int
    ts: int

    @property
    def fresh(self) -> bool:
        """У новой коллекции ещё нет ни своей нормы, ни продаж на вторичке."""
        return self.minted_in_window >= FRESH_SHARE * self.collection.minted


@dataclass
class _Counter:
    points: deque[tuple[int, int]] = field(default_factory=deque)       # (время, заминчено) за окно; первая — до него
    history: deque[tuple[int, int]] = field(default_factory=deque)      # редкие точки за сутки: собственная норма


class MintCounters:
    def __init__(self, *, window_sec: int, min_mints: int, ratio: float, max_minted: int):
        self._window, self._min, self._ratio, self._max = window_sec, min_mints, ratio, max_minted
        self._max_gap = max(120, window_sec // 6)           # счётчик абсолютный: обрыв короче темпа не искажает
        self._counters: dict[str, _Counter] = {}
        self._since: int | None = None
        self._last: int | None = None
        self._cleaned = 0

    @property
    def tracked(self) -> int:
        return len(self._counters)

    def feed_started(self, ts: int) -> None:
        """Подписка открылась заново. Сколько минтили без неё, неизвестно, и после долгого перерыва счёт — с нуля."""
        if self._last is None or ts - self._last > self._max_gap:
            self._counters.clear()
            self._since = ts

    def observe(self, ts: int, address: str, collection: CoreCollection) -> MintBurst | None:
        self._last = ts
        if ts - self._cleaned >= self._window:
            self._forget(ts)
        if collection.minted > self._max:
            return None
        counter = self._counters.get(address)
        if counter is None:
            counter = self._counters[address] = _Counter()
            # Подписка живёт дольше окна, а коллекции в ней не было: до этого уведомления в окне никто не минтил.
            watched = self._since is not None and ts - self._since >= self._window
            counter.points.append((ts, collection.minted - 1 if watched else collection.minted))
        points = counter.points
        if collection.minted < points[-1][1]:               # счёт не убывает; убыл — это уже другая коллекция
            points.clear()
            counter.history.clear()
        points.append((ts, collection.minted))
        while len(points) > 1 and points[1][0] <= ts - self._window:
            points.popleft()
        before_ts, before = points[0]
        minted = collection.minted - before
        usual = self._usual(counter, before_ts, before)
        if minted < self._min:
            return None
        burst = MintBurst(address=address, collection=collection, minted_in_window=minted, window_start=points[1][0],
                          ts=ts)
        return burst if burst.fresh or minted >= self._ratio * usual else None

    def _forget(self, now: int) -> None:
        """Сутки тишины: прежний темп коллекции уже ни о чём не говорит, а память не должна расти неделями."""
        self._counters = {address: counter for address, counter in self._counters.items()
                          if now - counter.points[-1][0] < HISTORY_SEC}
        self._cleaned = now

    def _usual(self, counter: _Counter, ts: int, minted: int) -> float:
        """Сколько минтов за такое же окно было раньше, до начала нынешнего."""
        history = counter.history
        if not history or ts - history[-1][0] >= self._window:
            history.append((ts, minted))
        while history and history[0][0] < ts - HISTORY_SEC:
            history.popleft()
        first_ts, first = history[0] if history else (ts, minted)
        return (minted - first) * self._window / (ts - first_ts) if ts - first_ts >= self._window else 0.0

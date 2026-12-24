"""Волна минта инскрипции: разные получатели одного тикера за час.

На EVM порог — 50 майнеров за час, дальше сообщение на каждое удвоение. На Solana
фона у признака нет (solmon/inscribe.py), поэтому есть ещё ступень пораньше: на AIRC-20 пятый получатель за час пришёл
через 3 минуты после открытия минта, а пятидесятый — через полтора часа.

Счёт в памяти, без запросов. Минтов может быть больше, чем прочитано (weight): тогда их число — оценка, а людей не
меньше, чем показано.
"""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Callable, Sequence

from solmon.inscribe import Found

EXAMPLES = 3


@dataclass(frozen=True)
class WaveView:
    key: str                            # «airc-20:airc:<программа>»
    protocol: str
    tick: str
    program: str
    minters: int
    mints: int
    partial: bool                       # прочитана часть минтов: людей не меньше
    first_ts: int
    last_ts: int
    amount: str | None
    supply: str | None
    number: int | None                  # наибольший номер минта, если программа его пишет
    previous: int                       # людей в прошлом сообщении; 0 — это первое
    signatures: tuple[str, ...]


@dataclass
class _Wave:
    protocol: str
    tick: str
    program: str = ""
    mints: deque[tuple[int, str, str, float]] = field(default_factory=deque)    # время, кому, подпись, вес
    people: Counter[str] = field(default_factory=Counter)
    amount: str | None = None
    supply: str | None = None
    number: int | None = None
    last_ts: int = 0


class InscriptionWaves:
    def __init__(self, *, window_sec: int, levels: Sequence[int], growth: float, forget_sec: int, max_keys: int = 5000):
        self._window, self._growth, self._forget, self._max_keys = window_sec, growth, forget_sec, max_keys
        self._levels = tuple(sorted(levels))
        self._waves: dict[str, _Wave] = {}
        self._told: dict[str, tuple[int, int]] = {}         # ключ → (людей в прошлом сообщении, когда)

    @property
    def tracked(self) -> int:
        return len(self._waves)

    def restore(self, key: str, minters: int, *, at: int) -> None:
        """О волне уже говорили до перезапуска."""
        if minters:
            self._told[key] = (minters, at)

    def observe(self, ts: int, signature: str, found: Found, *, weight: float = 1.0) -> None:
        ins = found.inscription
        if ins.op not in ("mint", "deploy"):
            return
        wave = self._waves.get(found.key)
        if wave is None:
            if len(self._waves) >= self._max_keys:          # тикер пишет кто угодно: мусор не должен съесть память
                return
            wave = self._waves[found.key] = _Wave(protocol=ins.protocol, tick=ins.tick)
        wave.last_ts = ts
        if ins.op == "deploy":
            wave.supply = ins.max or wave.supply
            return
        wave.program = found.program
        wave.amount = ins.amt or wave.amount
        wave.number = max(found.number, wave.number or 0) if found.number is not None else wave.number
        wave.mints.append((ts, found.recipient, signature, weight))
        wave.people[found.recipient] += 1

    def due(self, now: int, *, is_copy: Callable[[str], bool] = lambda program: False) -> list[WaveView]:
        """Волны, доросшие до следующей ступени. Каждая отдаётся один раз. is_copy — тикер программы уже занят: горстка
        кошельков бывает у любого клона, и о нём говорят, только когда придёт толпа, с последней ступени."""
        self._expire(now)
        ready = []
        for key, wave in self._waves.items():
            minters, previous = len(wave.people), self._told.get(key, (0, 0))[0]
            if not minters or minters < self._next_level(previous):
                continue
            if minters < self._levels[-1] and is_copy(wave.program):
                continue
            self._told[key] = (minters, now)
            ready.append(self._view(key, wave, minters, previous))
        return ready

    def _next_level(self, previous: int) -> float:
        step = next((level for level in self._levels if level > previous), None)
        return step if step is not None else previous * self._growth

    def _expire(self, now: int) -> None:
        for key in [key for key, (_, at) in self._told.items() if now - at > self._forget]:
            del self._told[key]
        for key in list(self._waves):
            wave = self._waves[key]
            while wave.mints and wave.mints[0][0] <= now - self._window:
                _, who, _, _ = wave.mints.popleft()
                wave.people[who] -= 1
                if not wave.people[who]:
                    del wave.people[who]
            if not wave.mints and (not wave.supply or now - wave.last_ts > self._forget):
                del self._waves[key]                        # объявленный тикер ждёт минта сутки, а не вечно

    @staticmethod
    def _view(key: str, wave: _Wave, minters: int, previous: int) -> WaveView:
        total = sum(weight for *_, weight in wave.mints)
        return WaveView(
            key=key, protocol=wave.protocol, tick=wave.tick, program=wave.program, minters=minters, mints=round(total),
            partial=round(total) > len(wave.mints), first_ts=wave.mints[0][0], last_ts=wave.mints[-1][0],
            amount=wave.amount, supply=wave.supply, number=wave.number, previous=previous,
            signatures=tuple(row[2] for row in list(wave.mints)[-EXAMPLES:]))

"""gas_spike: толпа на одном минте подняла комиссии сети.

На EVM газ — одна цена на всех, baseFee. На Solana базовая комиссия не меняется, а за скорость каждый доплачивает сам,
поэтому «газ» здесь — сумма доплат за блок. Норма — медиана прошлого часа без минтов. Виновник — минт, который своими
доплатами умножает её хотя бы вдвое: чужая крупная транзакция или дорогой для всей сети час его не создадут.

Пороги проверены на стартах LaunchMyNFT и Magic Eden. Retardio Cousins Classic (30.09.2026, 21:00 UTC, 35 904 транзакции
за минуту, 33 997 с ошибкой) поднял доплаты в 89 раз, SolanaBrokers (05.09.2026) — в 41, TOPU, Inc. (18.06.2025) — в 29.
Zghire (22.09.2026) с 1 911 транзакциями за минуту — только в 1.7: доплату всем ставил сайт. За 11 часов 21–22.12.2026
самым заметным был вызов MintLevercoinExo биржи Hylo: 11 кошельков за пять минут и рост в 1.1 раза.

Причина — только минт: за мемкоины дерутся так каждый день.
"""

from __future__ import annotations

import re
import statistics
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import NamedTuple, Sequence

from solmon.core_nft import mints_in
from solmon.fees import extra_fee
from solmon.inscribe import MEMO_PROGRAMS, find_inscriptions
from solmon.parse import INSTRUCTION_PREFIX, Tx, log_lines

NFT, INSCRIPTION, CALL = "минт NFT", "минт инскрипций", "минт"
HISTORY_SEC = 3600
CALM_SEC = 900                          # столько спокойствия — и следующая давка уже новая: у минта бывают фазы
HEATED = 5                              # во столько раз подорожало — новость, не дожидаясь минуты
KEPT = 15
# MintTo самой токен-программы — это выпуск токенов внутри любого DeFi, а не минт для толпы
_TOKENS = frozenset({"TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA", "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"})
# Токен на Solana — это счёт mint, и слово есть в вызовах, которые ничего не минтят: GetFeesWithQuoteMint зовут из
# каждой сделки pump.fun. Поэтому имя должно с него начинаться — самому или после слова о том, чей это минт
_MINT = re.compile(r"(?i)^(?:(?:public|private|allow_?list|white_?list|wl|og|free|paid|batch|multi|user|nft|open|sale|"
                   r"presale|claim|buy)_?(?:and_?)?)?mint(?!er)|inscri")


@dataclass(frozen=True)
class GasSpike:
    target: str                         # коллекция Core, программа или «протокол:тикер», если минтят через мемо
    kind: str
    name: str | None                    # у инскрипции — протокол и тикер
    call: str | None                    # имя вызова программы, если больше сказать о минте нечего
    payers: int                         # разных кошельков в прочитанных блоках: на деле их больше
    since: int                          # с какого блока они собраны
    began: int                          # когда об этой давке сказали впервые
    per_block: int                      # лампортов: сколько доплачивает минт за блок
    usual: int                          # сколько обычно доплачивает за блок вся сеть
    share: float                        # доля минта во всех доплатах этих блоков
    paid: int                           # доплата за транзакцию: столько и больше ставит половина кошельков
    top: int                            # и столько — каждый десятый
    mints: tuple[Tx, ...] = ()          # последние удачные минты
    tries: tuple[Tx, ...] = ()          # последние попытки, удачные тоже

    @property
    def ratio(self) -> float:
        return 1 + self.per_block / self.usual


class _Target(NamedTuple):
    address: str
    kind: str
    name: str | None = None
    call: str | None = None


@dataclass
class _Race:
    about: _Target
    hits: deque[tuple[int, str, int]] = field(default_factory=deque)            # время, кто платил, доплата
    mints: deque[tuple[int, Tx]] = field(default_factory=lambda: deque(maxlen=KEPT))
    tries: deque[tuple[int, Tx]] = field(default_factory=lambda: deque(maxlen=KEPT))


@dataclass
class _Told:
    began: int
    at: int
    ratio: float                        # пик: спад новостью не считается
    hot_at: int                         # когда порог был превышен в последний раз


class _Block(NamedTuple):
    ts: int
    paid: int                           # все доплаты
    others: int                         # доплаты тех, кто не минтит


class GasSpikes:
    def __init__(self, *, window_sec: int, min_payers: int, ratio: float, min_blocks: int, recheck_sec: int = 60):
        self._window, self._min_payers, self._ratio = window_sec, min_payers, ratio
        self._min_blocks, self._recheck = min_blocks, recheck_sec
        self._races: dict[str, _Race] = {}
        self._blocks: deque[_Block] = deque()
        self._told: dict[str, _Told] = {}

    @property
    def tracked(self) -> int:
        return len(self._races)

    @property
    def usual(self) -> int | None:
        """Сколько за блок доплачивает сеть без минтов. None — блоков прочитано мало, сравнивать не с чем."""
        if len(self._blocks) < self._min_blocks:
            return None
        return max(1, int(statistics.median(block.others for block in self._blocks)))

    def observe(self, ts: int, txs: Sequence[Tx]) -> None:
        """Все транзакции блока, неудачные тоже: за опоздание платят и они."""
        paid = others = 0
        for tx in sorted(txs, key=lambda tx: not tx.ok):    # удачные назовут коллекцию, и попытки достанутся ей
            extra = extra_fee(tx)
            paid += extra
            targets = self._targets(tx)
            if not targets:
                others += extra
            for target in targets:
                race = self._races.setdefault(target.address, _Race(target))
                if race.about.kind == CALL:                 # узнали о минте больше
                    race.about = target
                race.hits.append((ts, tx.payer, extra))
                race.tries.append((ts, tx))
                if tx.ok:
                    race.mints.append((ts, tx))
        self._blocks.append(_Block(ts, paid, others))

    def _targets(self, tx: Tx) -> list[_Target]:
        call = self._call(tx)
        if tx.ok:
            collections = {mint.collection for mint in mints_in(tx) if mint.collection}
        else:                                               # минта в ней нет, но коллекция среди счетов названа
            collections = {account for account in tx.accounts if call and account in self._races
                           and self._races[account].about.kind == NFT}
        if collections:
            return [_Target(collection, NFT) for collection in collections]
        mints = {_Target(found.inscription.key if found.program in MEMO_PROGRAMS else found.program, INSCRIPTION,
                         f"{found.inscription.protocol} {found.inscription.tick}")
                 for found in find_inscriptions(tx) if found.inscription.op == "mint"}
        return list(mints) or call

    @staticmethod
    def _call(tx: Tx) -> list[_Target]:
        """Первый вызов с именем минта. Он самый внешний: лаунчпад, а не то, что лаунчпад зовёт сам."""
        if not any(INSTRUCTION_PREFIX in line for line in tx.logs):
            return []
        for program, text in log_lines(tx.logs):
            call = text.removeprefix(INSTRUCTION_PREFIX)
            if call != text and program not in _TOKENS and _MINT.search(call):
                return [_Target(program, CALL, call=call)]
        return []

    def due(self, now: int) -> list[GasSpike]:
        self._expire(now)
        usual, ready = self.usual, []
        if usual is None:
            return ready
        for address, race in self._races.items():
            told = self._told.get(address)
            spike = self._spike(race, usual, began=told.began if told is not None else now)
            if spike is None or spike.ratio < self._ratio:
                continue
            if told is None:
                self._told[address] = _Told(began=now, at=now, ratio=spike.ratio, hot_at=now)
                ready.append(spike)
                continue
            told.hot_at = now
            if spike.ratio >= HEATED * told.ratio or (spike.ratio > told.ratio and now - told.at >= self._recheck):
                told.at, told.ratio = now, spike.ratio
                ready.append(spike)
        return ready

    def learn(self, program: str, collection: str) -> None:
        """Проверка узнала, за какую коллекцию бьются попытки у этой программы. Дальше это одна давка, а не две."""
        attempts, told = self._races.pop(program, None), self._told.pop(program, None)
        if attempts is None:
            return
        race = self._races.get(collection)
        if race is None:
            attempts.about = _Target(collection, NFT)
            self._races[collection] = attempts
        else:                                               # первые минты успели раньше ответа узла
            race.hits = deque(sorted((*attempts.hits, *race.hits), key=lambda hit: hit[0]))
        if told is not None:
            self._told.setdefault(collection, told)

    def _spike(self, race: _Race, usual: int, *, began: int) -> GasSpike | None:
        """Судят по последним блокам, где набралась толпа, а не по всему окну: белый список мог минтить спокойно, а
        давка началась только что."""
        extras: dict[str, list[int]] = defaultdict(list)
        since = None
        for ts, payer, extra in reversed(race.hits):
            if ts != since and len(extras) >= self._min_payers:
                break
            since = ts
            extras[payer].append(extra)
        if since is None or len(extras) < self._min_payers:
            return None
        blocks = [block for block in self._blocks if block.ts >= since]
        mine, everyone = sum(map(sum, extras.values())), sum(block.paid for block in blocks)
        by_wallet = sorted(statistics.median(paid) for paid in extras.values())
        target = race.about
        return GasSpike(target=target.address, kind=target.kind, name=target.name, call=target.call,
                        payers=len(extras), since=since, began=began, per_block=mine // len(blocks), usual=usual,
                        share=mine / everyone if everyone else 0.0, paid=int(statistics.median(by_wallet)),
                        top=int(by_wallet[len(by_wallet) * 9 // 10]), mints=tuple(tx for _, tx in race.mints),
                        tries=tuple(tx for _, tx in race.tries))

    def _expire(self, now: int) -> None:
        while self._blocks and self._blocks[0].ts <= now - HISTORY_SEC:
            self._blocks.popleft()
        self._told = {address: told for address, told in self._told.items() if now - told.hot_at < CALM_SEC}
        for address in list(self._races):
            race = self._races[address]
            for fresh in (race.hits, race.mints, race.tries):
                while fresh and fresh[0][0] <= now - self._window:
                    fresh.popleft()
            if not race.hits:
                del self._races[address]

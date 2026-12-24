"""Связка: данные сети → детекторы → алерт. Сеть и расписание — в runner.py, поэтому прогон по записанным блокам идёт
через тот же код, что и живая работа.

Инскрипцию находят по байткоду новой программы, ещё до минта, а минты потом считают опросом её подписей. Программу,
которая собирает JSON на ходу, выдаёт выборка блоков: один увиденный минт — и она в том же опросе.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import time
from dataclasses import dataclass
from typing import Awaitable, Callable, Iterable, Protocol

from monitor.alerts.pipeline import AlertPipeline, SuppressAlert
from monitor.market import compact
from monitor.models import Alert
from solmon.cards import launch_card, wave_card
from solmon.core_nft import CoreCollection
from solmon.crowd import trace
from solmon.detectors.bursts import ProgramBursts
from solmon.detectors.gas import GasSpike, GasSpikes
from solmon.detectors.mints import Airdrop, MintBurst, MintCounters
from solmon.detectors.sales import Sale, Sales, TooEarly
from solmon.detectors.waves import InscriptionWaves
from solmon.inscribe import MEMO_PROGRAMS, find_inscriptions
from solmon.launchpad import MACHINE, PROGRAM, Launch, parse_launch
from solmon.parse import Tx, parse_tx
from solmon.payments import floor_of, payment_in
from solmon.programs import ProgramInfo, refusal
from solmon.registry import SlotClock
from solmon.rpc import Block, RpcFailed, Signature, SolanaRpc
from solmon.sample import read_sample
from solmon.settings import Config
from solmon.store import SolStore

log = logging.getLogger("solmon.engine")

CHAIN = "solana"
LAUNCH, WAVE, ACTIVITY, MINT = "inscription_launch", "inscriptions", "program_activity", "mint_nft"
GAS, SALE = "gas_spike", "identical_deposits"
SOON, START = "mint_soon", "mint_start"
BUCKET_SEC = 300
PAGE = 1000
LAUNCH_MAX_TXS = 200                    # у AIRC-20 до открытия минта их было 16, к концу дня — 39 тысяч
LAUNCH_READ_TXS = 40                    # столько читается подряд ради точного счёта первых минтов
MINTS_PER_TX = 20
QUIET_TXS = 5                           # столько читает опрос, пока программа живёт одними торгами: новый минт увидит
# Отказ «мало людей» в самом начале не должен стоить всего минта или сбора: проверка повторяется по росту в полтора
# раза. Без роста хватает раза в полчаса — это десятки запросов, а карточка всё равно правится на месте.
ASK_GROWTH, ASK_MIN_SEC, ASK_MAX_SEC = 1.5, 30, 1800
RETRY_SEC = 60                          # узел не ответил на проверку сбора
FOLLOW_SEC = 600                        # о минте уже сказано: остаток и вторичка на карточке нужны свежими
DAY_SEC = 86400
SPAM_MIN = 2                            # разослал столько коллекций за сутки — остальные не проверяются
BORN_MAX = 2                            # завёл больше за сутки — это фабрика, а не команда с новым минтом

Check = Callable[[Alert], Awaitable[None]]


class Checks(Protocol):
    async def nft(self, alert: Alert, burst: MintBurst) -> None: ...

    async def newborn(self, alert: Alert, collection: CoreCollection, team: str) -> None: ...

    async def launch(self, alert: Alert, launch: Launch, moved: bool = False) -> None: ...

    async def activity(self, alert: Alert) -> None: ...

    async def gas(self, alert: Alert, spike: GasSpike) -> str | None: ...

    async def sale(self, alert: Alert, sale: Sale) -> None: ...


class Programs(Protocol):
    recent: dict[str, ProgramInfo]

    async def scan(self, clock: SlotClock) -> list[ProgramInfo]: ...

    async def with_first_deploy(self, program: str) -> ProgramInfo | None: ...


@dataclass
class _Watched:
    """Программа, минты которой считает опрос."""

    alive_at: int                       # деплой или последний минт: при нехватке места уходит самая старая
    last: str | None = None             # последняя прочитанная подпись
    txs: int = 0                        # сколько её транзакций видел опрос; первое чтение берёт до тысячи прежних
    minting: bool = True                # были ли минты в прошлом чтении; о новой программе это ещё неизвестно


class Engine:
    def __init__(self, *, config: Config, rpc: SolanaRpc, store: SolStore, registry: Programs, inspector: Checks,
                 pipeline: AlertPipeline, clock: Callable[[], float] = time.time):
        self.config = config
        self._rpc, self._store, self._registry, self._inspector = rpc, store, registry, inspector
        self._pipeline, self._clock = pipeline, clock
        ins, act, mints = config.inscriptions, config.activity, config.mints
        self._waves = InscriptionWaves(window_sec=ins.window_sec, levels=ins.levels, growth=ins.growth,
                                       forget_sec=ins.forget_sec)
        self._bursts = ProgramBursts(window_sec=act.hits_window_sec, min_hits=act.min_hits, recheck_sec=act.recheck_sec)
        self._counters = MintCounters(window_sec=mints.window_sec, min_mints=mints.min_mints, ratio=mints.ratio,
                                      max_minted=mints.max_minted)
        self._watched: dict[str, _Watched] = {}
        self._minting: set[str] = set()                     # программы, о минте которых уже сказано
        self._polling = asyncio.Lock()                      # обход и опрос идут разом, а подпись у программы одна
        # Адрес → когда проверяли, сколько минтов или платежей было в окне и когда проверить снова, даже без роста
        self._asked: dict[str, tuple[int, int, int]] = {}
        self._airdrops: dict[str, dict[str, int]] = {}      # хозяин → разосланные коллекции и когда их отсеяли
        self._born: dict[str, dict[str, int]] = {}          # хозяин → его новые коллекции, о которых сказано
        self._teams = dict(mints.teams)                     # кошелёк команды → её минт, который собрал толпу
        gas = config.gas
        self._gas = GasSpikes(window_sec=gas.window_sec, min_payers=gas.min_payers, ratio=gas.ratio,
                              min_blocks=gas.min_blocks, recheck_sec=gas.recheck_sec)
        sales = config.sales
        self._sales = Sales(window_sec=sales.window_sec, min_payers=sales.min_payers)
        self._floor = floor_of(sales.min_sol, sales.min_usd)
        # Своя очередь у каждого сигнала: 23.12.2026 минты ждали до четырёх минут, пока проверялись сборы на адрес
        self._queues: dict[str, asyncio.Queue[tuple[Alert, Check | None]]] = {
            signal: asyncio.Queue() for signal in (GAS, MINT, SOON, START, WAVE, LAUNCH, ACTIVITY, SALE)}

    def _now(self) -> int:
        return int(self._clock())

    async def start(self) -> None:
        """О каких волнах и командах уже сказано: перезапуск не должен повторять сообщения."""
        self._teams |= await self._store.teams()
        since = self._now() - self.config.inscriptions.forget_sec
        for key, at in (await self._store.alerts.last_sent()).items():
            _, contract, signal = key
            if signal == WAVE:
                self._minting.add(contract.rsplit(":", 1)[-1])
            if signal == WAVE and at > since:
                self._waves.restore(contract, int(await self._store.alerts.max_value_in_window(key, since)), at=int(at))

    @property
    def state(self) -> str:
        usual = f"сеть доплачивает {compact(self._gas.usual / 1e9)} SOL за блок, " if self._gas.usual else ""
        return (f"молодых программ {len(self._registry.recent)}, из них под опросом {len(self._watched)}, "
                f"волн инскрипций {self._waves.tracked}, {usual}"
                f"алертов в очереди {sum(queue.qsize() for queue in self._queues.values())}")

    # --- программы с текстом инскрипции в байткоде --------------------------------------------------

    async def scan_deploys(self, slot: int) -> None:
        cfg = self.config.inscriptions
        found = await self._registry.scan(SlotClock(slot, self._now()))
        if not cfg.enabled:
            return
        now = self._now()                                   # первый обход идёт минут пятнадцать
        horizon = now - self.config.deploys.horizon_days * 86400
        self._watched = {program: it for program, it in self._watched.items() if it.alive_at > horizon}
        for info in sorted(self._registry.recent.values(), key=lambda info: -info.deploy_slot):
            if info.protocol:
                self._watch(info.program, info.deploy_ts)
        ready = [info for info in found if info.protocol and now - info.deploy_ts <= cfg.launch_max_age_hours * 3600]
        tickers = {info.ticker for info in ready if info.ticker}
        rivals = {info.program for info in self._registry.recent.values() if info.ticker in tickers}
        await self._poll_each({*rivals, *(info.program for info in ready)}, now)
        self._tell_waves(now)
        for info in ready:
            if info.program not in self._minting:           # минт уже идёт — о нём и сообщение, а не о готовности
                await self._announce(info, now)

    async def _announce(self, info: ProgramInfo, now: int) -> None:
        if await self._store.alerts.count_since((CHAIN, info.program, LAUNCH), 0):
            return
        elder, taken = self._elder(info)
        if taken:                                           # клонов плодят десятками: скажет о них только толпа
            log.info("программа %s не анонсируется: тикер занят программой %s", info.program, elder.program)
            return
        mints, exact = 0, True
        try:
            info = await self._registry.with_first_deploy(info.program) or info
            history = await self._rpc.signatures(info.program, limit=LAUNCH_MAX_TXS + 1)
            if len(history) > LAUNCH_MAX_TXS:
                log.info("программа %s не анонсируется: ею уже пользовались, транзакций больше %d", info.program,
                         LAUNCH_MAX_TXS)
                return
            mints, exact = await self._mints_so_far(history)
        except RpcFailed as exc:                            # анонс важнее этих двух чисел
            log.info("история программы %s не прочитана: %s", info.program, exc)
        alert = self._alert(LAUNCH, info.program, now, metric="programs", value=1.0)
        alert.contract_label = info.name
        alert.card = launch_card(info, now=now, mints=mints, exact=exact, elder=elder)
        self._offer(alert)

    def _is_copy(self, program: str) -> bool:
        return self._elder(self._registry.recent.get(program))[1]

    def _elder(self, info: ProgramInfo | None) -> tuple[ProgramInfo | None, bool]:
        """Чужая программа с тем же тикером, задеплоенная раньше, и занят ли тикер: пользуется ли ею толпа.

        Пустая старшая не значит ничего: за 29 часов до запуска AIRC-20 её команда выложила с другого кошелька пробную
        сборку, 23 транзакции. Если самую старую задеплоил тот же кошелёк, это новая версия своей программы, а не копия.
        """
        if info is None or info.ticker is None:
            return None, False
        same = sorted((other for other in self._registry.recent.values()
                       if other.ticker == info.ticker and other.deploy_slot < info.deploy_slot),
                      key=lambda other: other.deploy_slot)
        own = {other.program for other in same if info.authority is not None and other.authority == info.authority}
        if not same or same[0].program in own:
            return None, False
        foreign = [other for other in same if other.program not in own]
        popular = next((other for other in foreign if self._used(other.program)), None)
        return popular or foreign[0], popular is not None

    def _used(self, program: str) -> bool:
        watched = self._watched.get(program)
        return watched is not None and watched.txs > LAUNCH_MAX_TXS

    async def _mints_so_far(self, history: list[Signature]) -> tuple[int, bool]:
        """Пробные минты автора и точен ли их счёт. Если прочитано не всё, это оценка. Номер, если программа его пишет,
        точнее неё, но верят ему в меру: текст в логе чужой, и тысячным минт на десятой транзакции быть не может."""
        done = [row for row in history if row.ok]
        txs = await read_sample(self._rpc, done, LAUNCH_READ_TXS)
        mints = [found for tx in txs for found in find_inscriptions(tx) if found.inscription.op == "mint"]
        if len(txs) == len(done):
            return len(mints), True
        numbered = max((found.number for found in mints if (found.number or 0) <= MINTS_PER_TX * len(done)
                        and found.number is not None), default=0)
        return max(numbered, round(len(mints) * len(done) / len(txs)) if txs else 0), False

    def _watch(self, program: str, alive_at: int) -> None:
        if program in self._watched:
            return
        if len(self._watched) >= self.config.inscriptions.max_programs:
            oldest = min(self._watched, key=lambda known: self._watched[known].alive_at)
            if self._watched[oldest].alive_at >= alive_at:
                return
            del self._watched[oldest]
        self._watched[program] = _Watched(alive_at)
        log.info("программа %s под опросом", program)

    async def poll_inscriptions(self) -> None:
        now = self._now()
        await self._poll_each(self._watched, now)
        self._tell_waves(now)

    async def _poll_each(self, programs: Iterable[str], now: int) -> None:
        """Старшие первыми: по ним видно, занят ли тикер, а блок может прийти между двумя опросами."""
        known = self._registry.recent
        for program in sorted(programs, key=lambda program: known[program].deploy_slot if program in known else 0):
            await self._poll(program, now)

    async def _poll(self, program: str, now: int) -> None:
        async with self._polling:
            await self._read_new(program, now)

    async def _read_new(self, program: str, now: int) -> None:
        cfg, watched = self.config.inscriptions, self._watched.get(program)
        if watched is None:
            return
        try:
            rows = await self._rpc.signatures(program, limit=PAGE, until=watched.last)
            fresh = [row for row in rows if row.ok and row.ts > now - cfg.window_sec]
            txs = await read_sample(self._rpc, fresh, cfg.max_txs_per_poll if watched.minting else QUIET_TXS)
        except RpcFailed as exc:                            # подпись не сдвинута: дочитает следующий опрос
            log.warning("программа %s не опрошена: %s", program, exc)
            return
        weight, last_mint = len(fresh) / len(txs) if txs else 1.0, None
        for tx in reversed(txs):                            # узел отдаёт новые первыми, а окно ждёт порядок времени
            for found in find_inscriptions(tx):
                self._waves.observe(tx.ts, tx.signature, found, weight=weight)
                if found.inscription.op == "mint":
                    last_mint = tx.ts
        if txs:                                             # тихая минута ничего не говорит о том, кончился ли минт
            watched.minting = last_mint is not None
            watched.alive_at = max(watched.alive_at, last_mint or 0)
        if rows:
            watched.last, watched.txs = rows[0].signature, watched.txs + len(rows)

    def _tell_waves(self, now: int) -> None:
        for wave in self._waves.due(now, is_copy=self._is_copy):
            self._minting.add(wave.program)
            info = self._registry.recent.get(wave.program)
            alert = self._alert(WAVE, wave.key, now, metric="minters", value=float(wave.minters))
            alert.window_start, alert.tx_hashes = wave.first_ts, list(wave.signatures)
            alert.contract_label = info.name if info is not None else None
            elder, taken = self._elder(info)
            if info is not None and info.authority and not taken:
                alert.details["owner"] = info.authority
            alert.card = wave_card(wave, info, window_sec=self.config.inscriptions.window_sec, elder=elder, taken=taken)
            self._offer(alert)

    # --- выборка блоков -----------------------------------------------------------------------------

    async def on_block(self, block: Block) -> None:
        inscriptions, activity = self.config.inscriptions.enabled, self.config.activity.enabled
        txs = [tx for tx in (parse_tx(raw, block.slot, block.ts) for raw in block.transactions) if tx is not None]
        if self.config.gas.enabled:
            self._look_for_rush(block.ts, txs)
        if self.config.sales.enabled:
            self._look_for_sales(block.ts, txs)
        for tx in txs:
            if not tx.ok:
                continue
            for found in find_inscriptions(tx) if inscriptions else ():
                if found.program in MEMO_PROGRAMS:          # мемо пишет вся сеть, опросить его нельзя: счёт по выборке
                    self._waves.observe(block.ts, tx.signature, found, weight=self.config.blocks.every)
                elif found.inscription.op == "mint":
                    self._watch(found.program, block.ts)
            if activity:
                for program in tx.direct & self._registry.recent.keys() - self._watched.keys():
                    if self._worth_checking(program, block.ts):
                        self._bursts.observe(block.ts, program, trace(tx, program))
        self._tell_waves(block.ts)
        for program in self._bursts.suspects(block.ts):
            self._offer(self._alert(ACTIVITY, program, block.ts, metric="txs"), self._inspector.activity)

    def _look_for_rush(self, now: int, txs: list[Tx]) -> None:
        self._gas.observe(now, txs)
        for spike in self._gas.due(now):
            self._offer(self._alert(GAS, spike.target, now, metric="ratio", value=spike.ratio),
                        functools.partial(self._check_rush, spike=spike))

    async def _check_rush(self, alert: Alert, spike: GasSpike) -> None:
        collection = await self._inspector.gas(alert, spike)
        if collection is not None:
            self._gas.learn(spike.target, collection)

    def _look_for_sales(self, now: int, txs: list[Tx]) -> None:
        for tx in txs:
            payment = payment_in(tx, self._floor)
            if payment is not None:
                self._sales.observe(now, payment)
        for sale in self._sales.suspects(now):
            if self._time_to_ask(sale.recipient, now, sale.payments):
                self._offer(self._alert(SALE, sale.recipient, now, metric="deposits"),
                            functools.partial(self._check_sale, sale=sale))

    async def _check_sale(self, alert: Alert, sale: Sale) -> None:
        """Повод жив, пока платежи в окне, и повтор в каждом блоке упавшему узлу не поможет."""
        try:
            await self._inspector.sale(alert, sale)
        except RpcFailed as exc:
            raise TooEarly(f"узел не ответил: {exc}", RETRY_SEC) from None

    def _worth_checking(self, program: str, now: int) -> bool:
        cfg, info = self.config.activity, self._registry.recent[program]
        return info.protocol is None and refusal(info, now, max_age_days=cfg.max_age_days,
                                                 ignore_calls=cfg.ignore_calls) is None

    # --- коллекции Core -----------------------------------------------------------------------------

    def on_feed_open(self, ts: int) -> None:
        self._counters.feed_started(ts)

    def on_collection(self, ts: int, address: str, collection: CoreCollection) -> None:
        if collection.minted == 0:
            self._look_for_team(ts, address, collection)
        burst = self._counters.observe(ts, address, collection)
        if burst is not None and not self._spammer(collection.authority, ts) \
                and self._time_to_ask(address, ts, burst.minted_in_window):
            self._offer(self._alert(MINT, address, ts, metric="minters"),
                        functools.partial(self._check_mint, burst=burst))

    def _look_for_team(self, now: int, address: str, collection: CoreCollection) -> None:
        """Коллекцию AIRC Agents команда AIRC-20 завела за 73 минуты до минта."""
        owner = collection.authority
        team, told = self._teams.get(owner), _lately(self._born, owner, now)
        if team is None or len(told) >= BORN_MAX:
            return
        self._born[owner] = {**told, address: now}
        self._offer(self._alert(SOON, address, now, metric="collections", value=1.0),
                    functools.partial(self._check_born, collection=collection, team=team))

    async def _check_born(self, alert: Alert, collection: CoreCollection, team: str) -> None:
        if await self._store.alerts.count_since(alert.key, 0):
            raise SuppressAlert("об этой коллекции уже сказано")
        await self._inspector.newborn(alert, collection, team)

    async def scan_launches(self) -> None:
        """Старты LaunchMyNFT. Все автоматы разом — это один запрос, а дату ставят и тем, что созданы год назад."""
        cfg, now = self.config.launches, self._now()
        for address, data in (await self._rpc.accounts_of(PROGRAM, MACHINE)).items():
            launch = parse_launch(data)
            if launch is None or launch.supply < cfg.min_supply or len(launch.phases) < cfg.min_phases:
                continue
            start = launch.opens.start
            if not now < start <= now + cfg.horizon_days * DAY_SEC:
                continue
            # Два сообщения на старт — когда о нём стало известно и перед самим минтом, — и ещё одно, если его перенесли
            soon = start - cfg.remind_sec
            told = await self._store.last_told((CHAIN, address, START))
            moved = told is not None and abs(start - told[0]) > cfg.remind_sec
            if told is None or moved or told[1] < soon <= now:
                self._offer(self._alert(START, address, now, metric="start", value=float(start)),
                            functools.partial(self._inspector.launch, launch=launch, moved=moved))

    def _spammer(self, owner: str, now: int) -> bool:
        # shortcut: у сервиса, который заводит коллекции всем от своего имени, пропал бы и настоящий минт; встретится
        # такой — считать долю раздач, а не их число
        return len(_lately(self._airdrops, owner, now)) >= SPAM_MIN

    async def _check_mint(self, alert: Alert, burst: MintBurst) -> None:
        try:
            await self._inspector.nft(alert, burst)
        except Airdrop as exc:
            owner, now = burst.collection.authority, alert.created_at
            if exc.payer == owner:                          # хозяином вписывают и чужой адрес, без его подписи
                self._airdrops[owner] = {**_lately(self._airdrops, owner, now), burst.address: now}
            raise
        self._ask_again(alert, FOLLOW_SEC)

    def _time_to_ask(self, address: str, ts: int, size: int) -> bool:
        """Пора ли проверить адрес запросами. Ответ «да» сразу засчитан как проверка."""
        if len(self._asked) > 500:
            self._asked = {known: seen for known, seen in self._asked.items() if ts - seen[0] < 3600}
        again = ts + ASK_MAX_SEC
        if address in self._asked:
            at, was, due = self._asked[address]
            if ts < due:
                if ts - at < ASK_MIN_SEC or size < ASK_GROWTH * was:
                    return False
                again = due                                 # проверку по росту может съесть cooldown: срок остаётся
        self._asked[address] = (ts, size, again)
        return True

    # --- отправка -----------------------------------------------------------------------------------

    @staticmethod
    def _alert(signal: str, contract: str, now: int, *, metric: str, value: float = 0.0) -> Alert:
        return Alert(chain=CHAIN, signal=signal, contract=contract, bucket_start=now // BUCKET_SEC * BUCKET_SEC,
                     metric=metric, value=value, created_at=now)

    def _offer(self, alert: Alert, check: Check | None = None) -> None:
        """В очередь: проверка стоит секунд, а блоки и счётчики ждать не должны."""
        self._queues[alert.signal].put_nowait((alert, check))

    async def run_alerts(self) -> None:
        await asyncio.gather(*map(self._send_from, self._queues.values()))

    async def _send_from(self, queue: asyncio.Queue[tuple[Alert, Check | None]]) -> None:
        while True:
            await self._submit(*await queue.get())

    async def drain(self) -> None:
        for queue in self._queues.values():
            while not queue.empty():
                await self._submit(*queue.get_nowait())

    async def _submit(self, alert: Alert, check: Check | None) -> None:
        try:
            await self._pipeline.submit(alert, functools.partial(self._run_check, check) if check is not None else None)
        except Exception:  # noqa: BLE001 — один алерт не должен остановить остальные
            log.exception("%s %s: алерт не отправлен", alert.signal, alert.contract)
        if "owner" in alert.details:                        # хозяина вписывают последним, когда проверка уже пройдена
            self._teams[alert.details["owner"]] = alert.contract_label or alert.contract

    def _ask_again(self, alert: Alert, seconds: int) -> None:
        at, size, _ = self._asked.get(alert.contract, (alert.created_at, 0, 0))
        self._asked[alert.contract] = (at, size, at + seconds)

    async def _run_check(self, check: Check, alert: Alert) -> None:
        """Непроверенный алерт — это голый адрес без смысла. Узел не ответил — проверка повторится при первом случае."""
        try:
            await check(alert)
        except TooEarly as exc:
            self._ask_again(alert, exc.again_sec)
            raise
        except SuppressAlert:
            raise
        except RpcFailed as exc:
            self._bursts.retry(alert.contract)
            self._asked.pop(alert.contract, None)
            raise SuppressAlert(f"узел не ответил: {exc}") from None
        except Exception as exc:  # noqa: BLE001
            log.exception("%s %s: ошибка в проверке", alert.signal, alert.contract)
            raise SuppressAlert(f"ошибка в проверке: {type(exc).__name__}") from None


def _lately(book: dict[str, dict[str, int]], owner: str, now: int) -> dict[str, int]:
    """Коллекции хозяина из книги за последние сутки."""
    return {address: at for address, at in book.get(owner, {}).items() if now - at < DAY_SEC}

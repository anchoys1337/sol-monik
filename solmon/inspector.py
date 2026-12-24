"""Проверка подозрения адресными запросами — после cooldown и до отправки.

Счётчик и выборка блоков дают только повод. Здесь читается часть транзакций: толпа это или один бот, почём минт, есть
ли вторичный рынок, новая ли программа. Отказ — SuppressAlert со словами почему: он попадает в журнал отброшенных.
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import logging
from collections import Counter
from typing import Any, Awaitable, Protocol, Sequence

import aiohttp

from monitor.alerts.cards import number
from monitor.alerts.pipeline import SuppressAlert
from monitor.market import compact
from monitor.mint_link import mint_link
from monitor.mint_progress import MintProgressView, duration
from monitor.models import Alert
from monitor.opensea import CollectionInfo
from monitor.text import plural
from solmon.base58 import b58decode
from solmon.cards import MINTS, activity_card, gas_card, nft_card, sale_card, soon_card, start_card
from solmon.core_nft import (COLLECTION_KEY, CoreCollection, CoreMint, candy_supply, machine_of, mints_in,
                             parse_collection)
from solmon.crowd import crowd_of
from solmon.detectors.gas import CALL, NFT, GasSpike
from solmon.detectors.mints import Airdrop, MintBurst
from solmon.detectors.sales import Sale, TooEarly
from solmon.fingerprint import CORE
from solmon.launchpad import Launch, Page, machines_in, supply_in
from solmon.metadata import Metadata
from solmon.parse import Tx
from solmon.payments import SHARE, SOL, Payment, floor_of, income, payment_in, terms_of
from solmon.programs import ProgramInfo, refusal
from solmon.rpc import RpcFailed, Signature, SolanaRpc
from solmon.sample import read_sample
from solmon.settings import Config
from solmon.store import SolStore
from solmon.volt import Listing

log = logging.getLogger("solmon.inspector")

CHAIN = "solana"
PAGE = 1000
PAST_WINDOWS = 3                        # с чем сравнивать нынешнее окно коллекции
MIN_SEEN = 5                            # меньше минтов в выборке — судить обо всех остальных не по чему
TEAM_MAX = 20                           # у площадки, которая заводит коллекции всем от своего имени, их сотни
FARM_MIN = 8                            # от стольких сами платящих кошельков одинаковый остаток — не совпадение
FREE_MAX = 2_000_000                    # лампортов: 0.002 SOL — это сборы, а не цена
MACHINE_HEAD = 128                      # в начале счёта автомата — выдано и всего
PATIENCE_SEC = 3                        # столько карточка ждёт каждую подробность: минт на 9 000 штук кончился за 45 с
SETTLE_SEC, SETTLE_TRIES = 15, 3        # подписи узел отдаёт только из завершённых блоков, это около 13 секунд
SHARED = 0.8                            # счёт стоит у стольких попыток — значит, бьются за него
ACCOUNTS_MAX = 100                      # больше getMultipleAccounts не принимает
RECOUNT_SEC, RECOUNT_MAX_SEC = 180, 1800       # когда пересчитать сбор, которому не хватило платежей
HISTORY_PAGES = 5                       # подписей получателя платежей: у сервисов их тысячи в час, всё не прочесть
# Кошелёк под сбор заводят перед самим сбором: у BOME и SLERF он был новым, у FIGHT Pass — с двумя пробами
NEW_SEC, OLD_SHARE = 2 * 86400, 0.1
LULL_SEC = 1800                         # полчаса без платежей: до этого был не этот сбор
WALLETS_CHECKED = 10                    # по стольким плательщикам судят обо всех
BORN_TOGETHER_SEC = 600                 # у фермы 22.12.2026 семь кошельков из семи созданы за две минуты
# Живой кошелёк: от стольких транзакций и не вчерашний. На предпродажи без цены шлют люди — у BOME и SLERF живых 38 из 43.
# FIGHT Pass по одной цене брали и с почти пустых: 15 из 33. У трёх ложных сборов 23.12.2026 — два из 66
ALIVE_TXS, ALIVE_SEC = 100, 3 * 86400
ALIVE_PRICED, ALIVE_UNPRICED = 0.2, 0.5
TOKEN_AMOUNT = 64                       # где в счёте токена лежит остаток


class Market(Protocol):
    async def collection(self, address: str) -> Listing | None: ...


class LaunchSite(Protocol):
    async def page(self, collection: str) -> Page | None: ...


class Files(Protocol):
    async def read(self, uri: str) -> Metadata | None: ...


class Programs(Protocol):
    async def with_first_deploy(self, program: str) -> ProgramInfo | None: ...


class Inspector:
    def __init__(self, rpc: SolanaRpc, registry: Programs, market: Market, files: Files, store: SolStore,
                 config: Config, pad: LaunchSite):
        self._rpc, self._registry, self._market, self._files, self._pad = rpc, registry, market, files, pad
        self._store, self.config = store, config
        self.patience, self.settle = PATIENCE_SEC, SETTLE_SEC

    # --- минт NFT -----------------------------------------------------------------------------------

    async def nft(self, alert: Alert, burst: MintBurst) -> None:
        cfg = self.config.mints
        rows = await self._rpc.signatures(burst.address, limit=PAGE)
        if rows:                                # пока проверка ждала, горячий минт ушёл дальше целой страницы подписей
            burst = dataclasses.replace(burst, ts=max(burst.ts, rows[0].ts))
        self._require_news(rows, burst)
        txs = await read_sample(self._rpc, _window(rows, burst.ts, cfg.window_sec), cfg.sample_txs)
        found = [(tx, mint) for tx in txs for mint in mints_in(tx) if mint.collection == burst.address]
        if not found:
            raise SuppressAlert(f"среди {len(txs)} проверенных транзакций коллекции минтов нет")
        self._require_no_airdrop(found)
        self._require_no_farm(found)
        people = len({mint.owner for _, mint in found})
        whole = len(found) >= burst.minted_in_window
        # Все проверенные — разные: значит, и непроверенные, скорее всего, тоже. Мало разных — их и есть мало.
        minters = people if whole or 2 * people <= len(found) else round(burst.minted_in_window * people / len(found))
        if minters < cfg.min_minters:
            wallets = plural(people, "разный кошелёк", "разных кошелька", "разных кошельков")
            raise SuppressAlert(f"{people} {wallets} на {len(found)} проверенных минтов")
        if not whole and len(found) < MIN_SEEN:
            raise SuppressAlert(f"в выборке {len(found)} {plural(len(found), *MINTS)}: о толпе по ним "
                                "не судят")
        listing = await self._listing(burst.address)
        self._require_volume(listing, burst)

        supply = await self._supply(txs)
        files = await self._files.read(burst.collection.uri)
        view = await self._progress(burst, supply)
        payers = {mint.payer for _, mint in found}
        link = await mint_link(None, CollectionInfo(slug="", project_url=files.site if files else None), view=view,
                               crowd=len(payers) > 1)
        name = (listing.name if listing else None) or burst.collection.name
        alert.value, alert.contract_label = float(minters), name
        alert.details["owner"] = burst.collection.authority       # его следующая коллекция — тоже новость
        alert.tx_hashes = [tx.signature for tx, _ in found[:3]]
        alert.image_url = (files.image if files else None) or (listing.image_url if listing else None)
        alert.card = nft_card(address=burst.address, name=name, minted=burst.collection.minted, supply=supply,
                              minters=people, checked=None if whole else len(found),
                              minted_in_window=burst.minted_in_window, window_sec=cfg.window_sec,
                              price=price_text(found), listing=listing, mint=link, view=view, cost=cost_of(found))

    async def newborn(self, alert: Alert, collection: CoreCollection, team: str) -> None:
        """Минтов ещё нет: известны только хозяин и то, что он сам написал о коллекции."""
        rows: list[Signature] = []
        for _ in range(SETTLE_TRIES):
            await asyncio.sleep(self.settle)
            if rows := await self._rpc.signatures(alert.contract, limit=PAGE):
                break
        made = await read_sample(self._rpc, rows[-1:], 1)
        if not made or collection.authority not in made[0].signers:
            raise SuppressAlert("под созданием коллекции нет подписи хозяина: вписать чужой адрес может кто угодно")
        owned = await self._rpc.accounts_of(CORE, bytes([COLLECTION_KEY]) + b58decode(collection.authority))
        if len(owned) > TEAM_MAX:
            has = f"{number(len(owned))} {plural(len(owned), 'коллекция', 'коллекции', 'коллекций')}"
            raise SuppressAlert(f"у хозяина {has}: это площадка, а не команда")
        files = await self._files.read(collection.uri)
        alert.contract_label, alert.image_url = collection.name, files.image if files else None
        site = await mint_link(None, CollectionInfo(slug="", project_url=files.site if files else None), crowd=False)
        alert.card = soon_card(address=alert.contract, name=collection.name, team=team, site=site)

    async def launch(self, alert: Alert, launch: Launch, moved: bool = False) -> None:
        """Всё важное уже прочитано из сети; здесь — имя, под которым коллекцию знают, и страница минта."""
        collection, page = await asyncio.gather(self._soon(self._collection(launch.collection)),
                                                self._soon(self._pad.page(launch.collection)))
        files = await self._soon(self._files.read(collection.uri)) if collection is not None else None
        if collection is not None and collection.name:
            launch = dataclasses.replace(launch, name=collection.name)
        alert.contract_label = launch.name
        alert.image_url = (page.image if page is not None else None) or (files.image if files else None)
        alert.card = start_card(launch, page, now=alert.created_at, moved=moved)

    @staticmethod
    def _require_no_airdrop(found: Sequence[tuple[Tx, CoreMint]]) -> None:
        """Сжатую NFT рассылают на чужие адреса сотнями: это спам, а не минт. У обычной NFT один плательщик — ещё не
        повод: каждая стоит денег, и так минтят через сервер проекта."""
        owners, payers = {mint.owner for _, mint in found}, {mint.payer for _, mint in found}
        if len(payers) == 1 and len(owners) > 1 and all(mint.compressed for _, mint in found):
            got = plural(len(owners), "получатель", "получателя", "получателей")
            raise Airdrop(f"раздача: {number(len(owners))} {got}, а платит один кошелёк", payers.pop())

    @staticmethod
    def _require_no_farm(found: Sequence[tuple[Tx, CoreMint]]) -> None:
        """Кошельки фермы пополняют одной суммой, и перед минтом у всех поровну; у людей остатки разные. Порог высокий:
        среди первых сорока минтов OnFuzzy 23.12.2026 одинаково было у 9 из 16, а потом пришли люди."""
        had = {mint.payer: tx.pre[0] for tx, mint in found if mint.payer == mint.owner and tx.pre}
        amount, times = Counter(had.values()).most_common(1)[0] if had else (0, 0)
        if len(had) >= FARM_MIN and times >= SHARE * len(had):
            raise SuppressAlert(f"ферма: у {times} из {len(had)} кошельков перед минтом было ровно "
                                f"{compact(amount / 1e9)} SOL")

    def _require_news(self, rows: Sequence[Signature], burst: MintBurst) -> None:
        """Старая коллекция идёт обычным темпом — это конвейер. Счётчик помнит норму сам, но после запуска ему сутки
        нечего вспомнить, а подписи коллекции показывают прошлые часы сразу и без лишних запросов."""
        if burst.fresh:
            return
        window = self.config.mints.window_sec
        usual = _usual(rows, burst.ts, window, whole=len(rows) < PAGE)
        if usual is None:
            raise SuppressAlert(f"конвейер: больше {number(PAGE)} транзакций за {duration(window)}, "
                                f"всего заминчено {number(burst.collection.minted)}")
        now = len(_window(rows, burst.ts, window))
        if now < self.config.mints.ratio * usual:
            raise SuppressAlert(f"коллекция идёт тем же темпом: {number(now)} за {duration(window)}, "
                                f"а обычно {number(round(usual))}")

    async def _listing(self, address: str) -> Listing | None:
        try:
            return await self._market.collection(address)
        except Exception as exc:  # noqa: BLE001 — рынок не стоит алерта
            log.warning("рынок не ответил: %s %s", type(exc).__name__, getattr(exc, "status", ""))
            return None

    def _require_volume(self, listing: Listing | None, burst: MintBurst) -> None:
        """Коллекции без вторички не нужны. Рынок молчит — алерт проходит. Новой это не
        касается: AIRC Agents 23.12.2026 проверялись через 26 секунд после первого минта, и отсеяло их отсутствие продаж."""
        minimum = self.config.mints.min_volume_sol
        if burst.fresh or listing is None or listing.volume_7d is None or listing.volume_7d >= minimum:
            return
        raise SuppressAlert(f"продаж за 7 дней на {compact(listing.volume_7d)} SOL — меньше {compact(minimum)} SOL")

    async def _supply(self, txs: Sequence[Tx]) -> int | None:
        """Лимит знает автомат Core Candy Machine или LaunchMyNFT; у минта через другую программу его взять негде."""
        txs = [tx for tx in txs if mints_in(tx)]            # в других вызовах площадки счета стоят иначе
        machine = next((address for address in map(machine_of, txs) if address), None)
        try:
            if machine is None:
                pad = await self._rpc.accounts(next(filter(None, map(machines_in, txs)), ()))
                return next((supply for one in pad if one is not None and (supply := supply_in(one.data))), None)
            account = await self._rpc.account(machine, offset=0, length=MACHINE_HEAD)
        except RpcFailed as exc:
            log.info("автомат не прочитан: %s", exc)
            return None
        state = candy_supply(account.data) if account is not None else None
        return state[1] if state is not None else None

    async def _progress(self, burst: MintBurst, supply: int | None) -> MintProgressView:
        minted = burst.collection.minted
        previous = await self._store.mint_progress.record(CHAIN, burst.address, ts=burst.ts, supply=minted,
                                                          supply_method=None, max_supply=supply)
        return MintProgressView(previous=previous, now=burst.ts, supply=minted, max_supply=supply)

    # --- давка за газ -------------------------------------------------------------------------------

    async def gas(self, alert: Alert, spike: GasSpike) -> str | None:
        """Отказов здесь нет: толпу и деньги показали сами блоки, а ответов ждать некогда. Фильтра вторички тоже: в
        первую минуту минта продать ещё никто не успел. Ответ — коллекция, если её пришлось искать по попыткам."""
        found = await self._soon(self._contested(spike.tries)) if spike.kind == CALL else None
        if found is not None:
            spike = dataclasses.replace(spike, target=found, kind=NFT, call=None)
        if spike.kind == NFT:
            await self._race_card(alert, spike)
        else:
            info = await self._soon(self._registry.with_first_deploy(spike.target))
            alert.contract_label = spike.name or (info.name if info is not None else None)
            alert.card = gas_card(spike, now=alert.created_at, info=info, base_ratio=self.config.gas.ratio)
        alert.value, alert.window_start = spike.ratio, spike.since
        alert.tx_hashes = [tx.signature for tx in (spike.mints or spike.tries)[-3:]]
        return found

    async def _race_card(self, alert: Alert, spike: GasSpike) -> None:
        found = [(tx, mint) for tx in spike.mints for mint in mints_in(tx) if mint.collection == spike.target]
        collection, supply, listing = await asyncio.gather(
            self._soon(self._collection(spike.target)), self._soon(self._supply(spike.mints)),
            self._soon(self._listing(spike.target)))
        files = await self._soon(self._files.read(collection.uri)) if collection is not None else None
        minted = collection.minted if collection is not None else None
        view = MintProgressView(previous=None, now=alert.created_at, supply=minted, max_supply=supply)
        link = await mint_link(None, CollectionInfo(slug="", project_url=files.site if files else None), view=view)
        name = (listing.name if listing else None) or (collection.name if collection is not None else None)
        alert.contract_label = name
        if collection is not None:
            alert.details["owner"] = collection.authority
        alert.image_url = (files.image if files else None) or (listing.image_url if listing else None)
        alert.card = gas_card(spike, now=alert.created_at, name=name, minted=minted, supply=supply,
                              price=price_text(found), listing=listing, mint=link, base_ratio=self.config.gas.ratio)

    async def _contested(self, tries: Sequence[Tx]) -> str | None:
        """Коллекция, за которую бьются. Удачного минта ещё нет, но каждая попытка собиралась писать в её счёт."""
        seen = Counter(account for tx in tries for account in tx.writable)
        shared = [account for account, times in seen.most_common(ACCOUNTS_MAX) if times >= SHARED * len(tries)]
        for address, account in zip(shared, await self._rpc.accounts(shared)):
            if account is not None and account.owner == CORE and parse_collection(account.data) is not None:
                return address
        return None

    async def _collection(self, address: str) -> CoreCollection | None:
        account = await self._rpc.account(address)
        return parse_collection(account.data) if account is not None else None

    async def _soon(self, answer: Awaitable[Any]) -> Any:
        """Ответ, если он пришёл вовремя."""
        try:
            return await asyncio.wait_for(answer, self.patience)
        except (TimeoutError, RpcFailed, aiohttp.ClientError, ValueError) as exc:
            log.info("карточка уходит без подробности: %s", exc if isinstance(exc, RpcFailed) else type(exc).__name__)
            return None

    # --- сбор платежами на один адрес ---------------------------------------------------------------

    async def sale(self, alert: Alert, sale: Sale) -> None:
        cfg, now = self.config.sales, alert.created_at
        await self._require_enough(sale.account, now)
        rows, whole = await self._history(sale.account, now - NEW_SEC)
        recent = _window(rows, now, cfg.window_sec)
        fresh = whole and sum(row.ts <= now - NEW_SEC for row in rows) <= OLD_SHARE * len(rows)
        usual = 0.0 if fresh else self._usual_flow(rows, len(recent), now, whole)
        txs = await read_sample(self._rpc, recent, cfg.sample_txs)
        floor = floor_of(cfg.min_sol, cfg.min_usd)
        paid = [payment for payment in (payment_in(tx, floor) for tx in txs)
                if payment is not None and payment.account == sale.account]
        if len(paid) < MIN_SEEN:
            asked = min(cfg.sample_txs, len(recent))
            if 2 * len(txs) < asked:                                # узел перегружен: о сборе это не говорит ничего
                raise RpcFailed("getTransaction", f"прочитано {len(txs)} из {asked}")
            raise SuppressAlert(f"платежей среди {len(txs)} проверенных транзакций {len(paid)}")
        terms = terms_of([payment.amount for payment in paid],
                         sum(income(tx, sale.account) >= floor[sale.token] for tx in txs))
        if terms is None:
            raise SuppressAlert("суммы неровные или приток смешанный: это не продажа")
        payments = round(len(recent) * len(paid) / len(txs))        # среди подписей бывают пыль и вывод собранного
        if payments < cfg.min_payments:
            raise self._too_early(f"около {payments} платежей", payments)
        people = len({payment.sender for payment in paid})
        if people < cfg.min_people * len(paid):
            wallets = plural(people, "разный кошелёк", "разных кошелька", "разных кошельков")
            raise SuppressAlert(f"{people} {wallets} на {len(paid)} проверенных платежей")
        await self._require_strangers(paid, now, ALIVE_UNPRICED if terms.unit is None else ALIVE_PRICED)
        alert.value, alert.tx_hashes = float(payments), [row.signature for row in recent[:3]]
        alert.card = sale_card(sale, terms, payments=payments, exact=len(paid) == len(txs), people=people,
                               checked=len(paid), window_sec=cfg.window_sec, now=now, usual=usual,
                               began=_began(rows) if usual < 1 else None,
                               balance=await self._soon(self._balance(sale)),
                               x402=sum(payment.x402 for payment in paid) >= SHARE * len(paid),
                               base=cfg.min_payments)

    async def _require_enough(self, account: str, now: int) -> None:
        """Счёт одним коротким запросом: поводов полтора десятка в час, и почти все кончаются на нём."""
        cfg, limit = self.config.sales, min(PAGE, 2 * self.config.sales.min_payments)
        rows = await self._rpc.signatures(account, limit=limit)
        count = len(_window(rows, now, cfg.window_sec))
        if count >= cfg.min_payments or len(rows) == limit and rows[-1].ts > now - cfg.window_sec:
            return
        raise self._too_early(f"{count} транзакций", count)

    def _too_early(self, found: str, count: int) -> TooEarly:
        """Чем дальше до порога, тем позже пересчёт."""
        cfg = self.config.sales
        return TooEarly(f"{found} за {_span(cfg.window_sec)}, порог {cfg.min_payments}",
                        min(RECOUNT_MAX_SEC, RECOUNT_SEC * cfg.min_payments // max(1, count)))

    async def _history(self, account: str, since: int) -> tuple[list[Signature], bool]:
        """Подписи счёта до since или до предела страниц, новые первыми, и вся ли это его история. Спрашивается у узла,
        который помнит всё: по ответу PublicNode любой сервис старше 30 часов — новый адрес."""
        rows: list[Signature] = []
        while len(rows) < HISTORY_PAGES * PAGE and (not rows or rows[-1].ts > since):
            page = await self._rpc.signatures(account, limit=PAGE, before=rows[-1].signature if rows else None,
                                              whole=True)
            rows += page
            if len(page) < PAGE:
                return rows, True
        return rows, False

    def _usual_flow(self, rows: Sequence[Signature], now_count: int, now: int, whole: bool) -> float:
        """Сервису платят каждый день: гача, пополнения, комиссии ботов. Сбор — это когда до него было тихо."""
        window = self.config.sales.window_sec
        usual = _usual(rows, now, window, whole=whole)
        if usual is None:
            raise SuppressAlert(f"постоянный поток: больше {number(len(rows))} транзакций за {_span(window)}")
        if now_count < self.config.sales.ratio * usual:
            raise SuppressAlert(f"платят как обычно: {number(now_count)} за {_span(window)}, а раньше "
                                f"{number(round(usual))}")
        return usual

    async def _require_strangers(self, paid: Sequence[Payment], now: int, share: float) -> None:
        """Платят разные люди, а не хозяин со своих кошельков. Ферму заводят пачками, а у людей дни рождения кошельков
        разные, и хотя бы у части из них есть своя жизнь."""
        senders = list(dict.fromkeys(payment.sender for payment in paid))
        chosen = senders[::max(1, len(senders) // WALLETS_CHECKED)][:WALLETS_CHECKED]
        pages = await asyncio.gather(*(self._rpc.signatures(sender, limit=PAGE, whole=True) for sender in chosen))
        born = [rows[-1].ts for rows in pages if 0 < len(rows) < PAGE]
        batched = sum(sum(abs(one - other) <= BORN_TOGETHER_SEC for other in born) > 1 for one in born)
        if batched >= SHARE * len(chosen):
            raise SuppressAlert(f"ферма: {batched} из {len(chosen)} проверенных кошельков созданы пачками")
        alive = sum(len(rows) == PAGE or len(rows) >= ALIVE_TXS and rows[-1].ts <= now - ALIVE_SEC for rows in pages)
        if alive < share * len(chosen):
            raise SuppressAlert(f"живых кошельков {alive} из {len(chosen)}: платят со своих пустых")

    async def _balance(self, sale: Sale) -> int | None:
        """Сколько денег на адресе сейчас, в мельчайших единицах."""
        native = sale.token == SOL
        account = await self._rpc.account(sale.account, offset=0 if native else TOKEN_AMOUNT, length=0 if native else 8)
        if account is None:
            return None
        return account.lamports if native else int.from_bytes(account.data, "little")

    # --- всплеск программы --------------------------------------------------------------------------

    async def activity(self, alert: Alert) -> None:
        cfg, now = self.config.activity, alert.created_at
        info = await self._registry.with_first_deploy(alert.contract)
        if info is None:
            raise SuppressAlert("программы нет в учёте")
        reason = refusal(info, now, max_age_days=cfg.max_age_days, ignore_calls=cfg.ignore_calls)
        if reason is not None:
            raise SuppressAlert(reason)
        rows = await self._rpc.signatures(alert.contract, limit=PAGE)
        recent = _window(rows, now, cfg.window_sec)
        capped = len(rows) >= PAGE and rows[-1].ts > now - cfg.window_sec
        if len(recent) < cfg.min_txs:
            raise SuppressAlert(f"{len(recent)} транзакций за {duration(cfg.window_sec)}, порог {cfg.min_txs}")
        crowd = crowd_of(await read_sample(self._rpc, recent, cfg.sample_txs), alert.contract)
        if crowd.people < cfg.min_people:
            wallets = plural(crowd.people, "разный кошелёк", "разных кошелька", "разных кошельков")
            raise SuppressAlert(f"{crowd.people} {wallets} на {crowd.txs} проверенных транзакций: похоже на бота")
        alert.value, alert.contract_label = float(len(recent)), info.name
        if info.authority:
            alert.details["owner"] = info.authority
        alert.tx_hashes = [row.signature for row in recent[:3]]
        alert.card = activity_card(info, txs=len(recent), capped=capped, window_sec=cfg.window_sec, crowd=crowd,
                                   now=now, base_txs=cfg.min_txs)


def _window(rows: Sequence[Signature], now: int, seconds: int) -> list[Signature]:
    return [row for row in rows if row.ok and now - seconds < row.ts <= now]


def _usual(rows: Sequence[Signature], now: int, window: int, *, whole: bool) -> float | None:
    """Сколько транзакций за такое же окно было раньше, в среднем по трём прошлым. whole — это вся история. None —
    подписи не достают и до начала нынешнего окна."""
    start = now - window
    covered = PAST_WINDOWS if whole else min(PAST_WINDOWS, (start - rows[-1].ts) / window)
    return len(_window(rows, start, round(covered * window))) / covered if covered > 0 else None


def _began(rows: Sequence[Signature]) -> int:
    """Когда пошли нынешние транзакции: до них было полчаса тишины или вообще ничего."""
    return next((newer.ts for newer, older in itertools.pairwise(rows) if newer.ts - older.ts > LULL_SEC), rows[-1].ts)


def _span(seconds: int) -> str:
    return "час" if seconds == 3600 else duration(seconds)


def _prices(found: Sequence[tuple[Tx, CoreMint]]) -> list[int]:
    """Лампортов за штуку у каждого, кто минтил и платил сам. Кто-то платит токенами — SOL о цене уже не говорят."""
    if any(tx.paid_tokens for tx, _ in found):
        return []
    per_tx = Counter(tx.signature for tx, _ in found)
    return [tx.payer_spend // per_tx[tx.signature] for tx, mint in found
            if mint.payer == mint.owner]


def cost_of(found: Sequence[tuple[Tx, CoreMint]]) -> float | None:
    """Самая высокая цена штуки в SOL: белый список берёт дешевле, но он закрыт. 0 — бесплатно, None — неизвестно."""
    highest = max(_prices(found), default=None)
    return None if highest is None else highest / 1e9 if highest > FREE_MAX else 0.0


def price_text(found: Sequence[tuple[Tx, CoreMint]]) -> str | None:
    """«0.01 SOL», «FREE», «0.01–0.05 SOL», «0.01 SOL, FREE у 3 из 15» — цена одной штуки. None — узнать не по чему:
    минтил сервер проекта или платили токенами."""
    prices = _prices(found)
    if not prices:
        return None
    paid = [price for price in prices if price > FREE_MAX]
    free = len(prices) - len(paid)
    if not paid:
        return "FREE"
    low, high = compact(min(paid) / 1e9), compact(max(paid) / 1e9)
    text = f"{low} SOL" if low == high else f"{low}–{high} SOL"
    return f"{text}, FREE у {free} из {len(prices)}" if free else text

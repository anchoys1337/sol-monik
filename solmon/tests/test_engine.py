"""Связка: от данных сети до алерта. Узел поддельный, транзакции настоящие, доставка — без канала."""

from __future__ import annotations

import asyncio
import base64
import json

import pytest

from monitor.alerts.format import short_hash
from monitor.alerts.pipeline import AlertPipeline, SuppressAlert
from solmon.base58 import b58encode
from solmon.core_nft import CoreCollection
from solmon.detectors.mints import Airdrop
from solmon.detectors.sales import TooEarly
from solmon.engine import Engine
from solmon.inscribe import MEMO_PROGRAMS
from solmon.programs import ProgramInfo
from solmon.rpc import Block, RpcFailed, SolanaRpc
from solmon.settings import load_config
from solmon.store import SolStore
from solmon.tests.conftest import FIXTURES
from solmon.tests.fakes import FakeClock, NodeError

AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"
RECIPIENT = "JeDN3AjUCnJUUDbTEmg1LKnSyKjCdZPCimPSoE4SpLD"
PAYER = "DtDsHXn7SwaLjtkzoLVMLRyuVLtRC8KYp7j5e5x8w2BV"
HOLDEM = "Ho1dem1111111111111111111111111111111111111"
TRIAL, CLONE = "6gmTEsmz2wWnDwPx6v9HScxgDWq9cbsfcwxCftYevyNZ", "2CQyHpHvUfUEsY9USA9hxFhCz7ineBSo5HVnQ8Xr3BU7"
COLLECTION = "36QPLjo8EtXBcMwhZQ1dz458dTUzvBYHeXQDj7Pr5GNx"
NOW = 1797944575
MINTING = f"airc-20:airc:{AIRC}"


def person(i: int) -> str:
    return b58encode(bytes([7]) * 30 + bytes([i // 256, i % 256]))


def program(address=AIRC, **changes):
    known = dict(programdata=f"pd-{address}", program=address, deploy_slot=1000, deploy_ts=NOW - 180, first_ts=NOW - 180,
                 name="airc20", protocol="airc-20", tick="airc", amount="1000", supply=21000, instructions=("Mint",),
                 domains=("airc20.com",))
    return ProgramInfo(**{**known, **changes})


def plain(address=HOLDEM, **changes):
    return program(address, **{**dict(name="holdem", protocol=None, tick=None, amount=None, supply=None, domains=()),
                               **changes})


class Registry:
    def __init__(self):
        self.recent, self.fresh = {}, []

    def add(self, info):
        self.recent[info.program] = info
        self.fresh.append(info)

    async def scan(self, _clock):
        fresh, self.fresh = self.fresh, []
        return fresh

    async def with_first_deploy(self, address):
        return self.recent.get(address)


class Inspector:
    """Проверка запросами покрыта отдельно (test_inspect.py); здесь важно, что и когда ей отдают."""

    def __init__(self):
        self.asked, self.refuse, self.fail = [], False, False
        self.airdrop = None                                 # кто платит за раздачу
        self.spikes, self.collection = [], None
        self.sales, self.again_sec = [], None               # когда проверка сбора просит пересчитать
        self.broken = False
        self.busy = None                                    # событие, которого ждёт проверка программы
        self.newborns, self.launches = [], []

    async def nft(self, alert, burst):
        self.asked.append((alert.contract, burst.minted_in_window))
        if self.airdrop:
            raise Airdrop("раздача: 45 получателей, а платит один кошелёк", self.airdrop)
        self._answer()
        alert.contract_label, alert.details["owner"] = burst.collection.name, burst.collection.authority

    async def newborn(self, alert, collection, team):
        self.newborns.append((alert.contract, collection.name, team))

    async def launch(self, alert, launch, moved=False):
        self.launches.append((alert.contract, launch.name, moved))

    async def activity(self, alert):
        self.asked.append((alert.contract, None))
        if self.busy is not None:
            await self.busy.wait()
        self._answer()

    async def gas(self, alert, spike):
        self.spikes.append(spike)
        return self.collection

    async def sale(self, alert, sale):
        self.sales.append((alert.contract, sale.account, sale.payments))
        if self.again_sec is not None:
            raise TooEarly("60 транзакций за час, порог 100", self.again_sec)
        self._answer()

    def _answer(self):
        if self.broken:
            raise KeyError("ошибка в коде проверки")
        if self.refuse:
            raise SuppressAlert("мало людей")
        if self.fail:
            raise RpcFailed("getTransaction", "HTTP 500")


@pytest.fixture
async def store():
    opened = await SolStore.open("sqlite:///:memory:")
    yield opened
    await opened.close()


@pytest.fixture
async def world(nodes, session, store, raw_txs):
    class World:
        def __init__(self, node):
            self.node, self.registry, self.inspector = node, Registry(), Inspector()
            self.clock, self.config, self.alerts = FakeClock(NOW), load_config(), []
            self.config.activity.min_hits = 3                   # свои пороги: правка config.yaml не должна ронять тесты
            self.config.mints.window_sec, self.config.mints.min_mints = 300, 20
            self.config.inscriptions.levels = [5, 50]
            self.config.gas.min_blocks, self.config.gas.min_payers = 3, 10
            self.config.sales.min_payers = 3
            self.rows, self.txs = {}, {}                        # программа → подписи, новые первыми
            self.repeat_cooldown = 0
            node.methods.update(getSignaturesForAddress=self._signatures,
                                getTransaction=lambda signature, _config: self.txs[signature])
            self.engine = self.restart()

        def _signatures(self, address, config):
            rows = self.rows.get(address, [])
            if isinstance(rows, Exception):
                raise rows
            stop = next((i for i, row in enumerate(rows) if row["signature"] == config.get("until")), len(rows))
            return rows[:stop][:config["limit"]]

        def restart(self):
            """Новый процесс на той же базе."""
            async def accept(alert):
                self.alerts.append(alert)
                await store.alerts.record(alert)

            ticks = FakeClock()
            pipeline = AlertPipeline([], cooldown_sec=1800, repeat_cooldown_sec=self.repeat_cooldown, suppress_cooldown_sec=0,
                                     clock=self.clock, on_accepted=accept,
                                     cooldown_overrides=self.config.alerts.cooldown_overrides)
            self.engine = Engine(config=self.config, rpc=SolanaRpc(session, [node.url], clock=ticks, sleep=ticks.sleep),
                                 store=store, registry=self.registry, inspector=self.inspector, pipeline=pipeline,
                                 clock=self.clock)
            return self.engine

        def mint(self, who, *, address=AIRC, ok=True, number=None, name="airc_mint"):
            text = json.dumps(raw_txs[name]["tx"]).replace(RECIPIENT, person(who)).replace(AIRC, address)
            if number is not None:
                text = text.replace("#5011", f"#{number}")
            raw = json.loads(text)
            signature = raw["transaction"]["signatures"][0] = f"s{len(self.txs)}"
            if not ok:
                raw["meta"]["err"] = {"InstructionError": []}
            self.txs[signature] = raw
            self.rows.setdefault(address, []).insert(0, {"signature": signature, "slot": 1, "blockTime": int(self.clock()),
                                                         "err": raw["meta"]["err"]})
            return raw

        def used(self, address, times):
            """Программой пользовались вчера: в окно минтов эти транзакции не попадают."""
            self.rows[address] = [{"signature": f"{address}-{i}", "slot": 1, "blockTime": NOW - 86400, "err": None}
                                  for i in range(times)]

        async def scan(self):
            await self.engine.scan_deploys(1000)
            await self.engine.drain()

        async def poll(self, after=60):
            self.clock.now += after
            await self.engine.poll_inscriptions()
            await self.engine.drain()

        async def block(self, *raw, after=9):
            self.clock.now += after
            await self.engine.on_block(Block(slot=1, ts=int(self.clock()), transactions=list(raw)))
            await self.engine.drain()

        @property
        def told(self):
            return [(alert.signal, alert.contract) for alert in self.alerts]

    node = await nodes()
    return World(node)


# --- программа с текстом инскрипции ----------------------------------------------------------------------

async def test_program_with_an_inscription_is_announced_before_the_mint(world):
    world.registry.add(program())
    await world.scan()
    [alert] = world.alerts
    assert (alert.signal, alert.contract) == ("inscription_launch", AIRC)
    assert alert.card.title == "airc-20 airc — программа готова"
    assert alert.card.text()[0] == "Задеплоена 3 мин назад, минтов ещё нет"


async def test_age_is_counted_at_the_end_of_a_long_scan(world):
    """Первый обход идёт 13 минут: возраст программы — на момент сообщения, а не начала обхода."""
    async def slow(_clock):
        world.clock.now += 13 * 60
        return [program(deploy_ts=NOW - 60, first_ts=NOW - 60)]

    world.registry.recent[AIRC], world.registry.scan = program(deploy_ts=NOW - 60), slow
    await world.scan()
    assert world.alerts[0].card.text()[0].startswith("Задеплоена 14 мин назад")


async def test_announcement_comes_once_even_after_an_upgrade_and_a_restart(world):
    world.registry.add(program())
    await world.scan()
    world.registry.add(program(deploy_slot=2000))
    await world.scan()
    world.restart()
    world.registry.add(program(deploy_slot=3000))
    await world.scan()
    assert world.told == [("inscription_launch", AIRC)]


@pytest.mark.parametrize("tick", ["airc", "AIRC"])
async def test_ready_program_with_a_taken_ticker_is_not_news(world, tick):
    """23.12.2026 за десять часов таких было две: стенд моста и чужой клон, 14 минтов за день. AIRC и airc для человека —
    один тикер."""
    world.registry.recent[AIRC] = program(deploy_ts=NOW - 2 * 86400, first_ts=NOW - 2 * 86400)
    world.used(AIRC, 201)
    world.registry.add(program(CLONE, deploy_slot=5000, tick=tick))
    await world.scan()
    assert world.alerts == []


async def test_trial_build_does_not_take_the_ticker(world):
    """Команда AIRC-20 за 29 часов до запуска выложила с другого кошелька пробную сборку, 23 транзакции. Счесть запуск
    после неё копией — значит промолчать о самом минте."""
    world.registry.recent[TRIAL] = program(TRIAL, deploy_slot=1, deploy_ts=NOW - 29 * 3600, authority="dev")
    world.used(TRIAL, 200)
    world.registry.add(program(authority="team"))
    await world.scan()
    for who in range(5):
        world.mint(who)
    await world.poll()
    assert [alert.signal for alert in world.alerts] == ["inscription_launch", "inscriptions"]
    for alert in world.alerts:
        assert "тикер" not in alert.card.title and "Сайт: airc20.com" in alert.card.buttons
        assert alert.card.text()[-1].startswith(f"Такой же тикер у программы {short_hash(TRIAL)}, она старше")


async def test_clone_of_a_popular_program_is_seen_behind_the_trial_build(world):
    """Самая старая с этим тикером — пробная сборка, но занял его запуск после неё."""
    world.registry.recent[TRIAL] = program(TRIAL, deploy_slot=1, authority="dev")
    world.registry.recent[AIRC] = program(deploy_slot=500, authority="team")
    world.used(TRIAL, 23)
    world.used(AIRC, 201)
    world.registry.add(program(CLONE, deploy_slot=900, authority="thief"))
    await world.scan()
    assert world.alerts == []


async def test_own_popular_version_does_not_take_the_ticker(world):
    """Пробная сборка с чужого кошелька, запуск, и его же вторая версия: копий здесь нет."""
    world.registry.recent[TRIAL] = program(TRIAL, deploy_slot=1, authority="dev")
    world.registry.recent["first"] = program("first", deploy_slot=500, authority="team")
    world.used("first", 201)
    world.registry.add(program(deploy_slot=900, authority="team"))
    await world.scan()
    assert world.told == [("inscription_launch", AIRC)]


async def test_elder_is_read_before_its_copy(world):
    """Занят ли тикер, надо знать раньше, чем в счёт пойдут минты копии: между двумя опросами успевает прийти блок."""
    world.registry.recent[AIRC] = program(deploy_slot=900)
    world.registry.recent[HOLDEM] = program(HOLDEM, deploy_slot=1)
    await world.scan()
    world.node.calls.clear()
    await world.poll()
    assert [params[0] for method, params in world.node.calls if method == "getSignaturesForAddress"] == [HOLDEM, AIRC]


async def test_new_version_by_the_same_wallet_is_not_a_copy(world):
    """Команда перед стартом может задеплоить программу заново. Назвать её копией — значит дать проспать минт. Чужая
    копия, успевшая между двумя версиями, этого не меняет: сравнивается самая старая."""
    world.registry.recent["old"] = program("old", deploy_slot=1, authority="team")
    world.registry.recent["copy"] = program("copy", deploy_slot=2, authority="thief")
    world.registry.add(program(deploy_slot=900, authority="team"))
    await world.scan()
    assert world.alerts[0].card.title == "airc-20 airc — программа готова"
    assert not any("Такой же тикер" in text for text in world.alerts[0].card.text())


async def test_program_without_an_owner_is_a_copy_too(world):
    """Обновления запрещены у обеих — хозяин неизвестен, а не один и тот же."""
    world.registry.recent["old"] = program("old", deploy_slot=1, authority=None)
    world.used("old", 201)
    world.registry.add(program(deploy_slot=900, authority=None))
    await world.scan()
    assert world.alerts == []


async def test_copy_is_news_only_when_a_crowd_mints_it(world):
    """Горстка кошельков бывает у любого клона. Толпа бросается минтить и подделку: о ней сказать надо, и сразу с
    предупреждением."""
    world.registry.recent[HOLDEM] = program(HOLDEM, programdata="old", deploy_slot=1, deploy_ts=NOW - 2 * 86400)
    world.registry.recent[AIRC] = program(authority="cloner")
    world.used(HOLDEM, 201)
    await world.scan()
    for who in range(20):
        world.mint(who)
    await world.poll()
    assert world.alerts == []
    for who in range(20, 50):
        world.mint(who)
    await world.poll()
    [alert] = world.alerts
    assert alert.signal == "inscriptions" and alert.contract.endswith(AIRC)
    assert "(тикер уже занят)" in alert.card.title and not any("в прошлом" in text for text in alert.card.text())
    assert alert.card.text()[-1] == f"Такой же тикер у программы {short_hash(HOLDEM)}, она старше: задеплоена 2 дн назад"
    born(world, person(200), "cloner")                          # имя у клона чужое, и команда вышла бы чужой
    await world.engine.drain()
    assert world.inspector.newborns == []


async def test_first_test_mints_are_told_in_the_announcement(world):
    for who in (1, 1, 2):
        world.mint(who)
    world.registry.add(program())
    await world.scan()
    assert world.alerts[0].card.text()[0] == "Задеплоена 3 мин назад, минтов пока 3"


async def test_author_tries_of_the_day_before_are_counted(world):
    """Пробные минты AIRC-20 были за сутки до открытия: «минтов ещё нет» — неправда, хотя за последний час тихо."""
    for who in (1, 1, 2, 3):
        world.mint(who)
    world.clock.now += 20 * 3600
    world.registry.add(program(deploy_ts=NOW, first_ts=NOW))
    await world.scan()
    assert world.alerts[0].card.text()[0] == "Задеплоена 20 ч назад, минтов пока 4"


async def test_first_mints_are_counted_exactly_while_there_are_few(world):
    """У копии AIRC-20 было 36 минтов в 22 транзакциях, а оценка по 15 из них давала 38."""
    for i in range(22):
        world.mint(i % 4, name="airc_mint" if i in (1, 2, 4, 5, 7, 8, 10, 11, 13, 14) else "airc_buy")
    world.registry.add(program())
    await world.scan()
    assert world.alerts[0].card.text()[0] == "Задеплоена 3 мин назад, минтов пока 10"


async def test_mint_number_written_by_the_program_is_used(world):
    """Прочитана выборка. Номер в логе говорит, сколько минтов было на самом деле, но последний могли и не прочесть."""
    for i in range(1, 63):
        world.mint(i % 4, number=3 * i)
    world.clock.now += 7200
    world.registry.add(program(deploy_ts=NOW - 180))
    await world.scan()
    assert world.alerts[0].card.text()[0] == "Задеплоена 2 ч 3 мин назад, минтов пока около 186"


async def test_finished_mint_is_not_announced(world):
    """Первый запуск на следующий день: программа моложе двух суток, но всё уже разобрали."""
    for i in range(250):
        world.mint(i)
    world.clock.now += 10 * 3600
    world.registry.add(program())
    await world.scan()
    assert world.alerts == [] and world.node.count("getTransaction") == 0


async def test_mint_found_through_blocks_is_not_announced_afterwards(world):
    raw = world.mint(1)
    await world.block(raw)
    for who in range(2, 8):
        world.mint(who)
    await world.poll()
    assert world.told == [("inscriptions", MINTING)]
    world.registry.add(program())
    await world.scan()
    world.restart()
    await world.engine.start()
    world.registry.add(program(deploy_slot=2000))
    await world.scan()
    assert world.told == [("inscriptions", MINTING)]


async def test_scan_and_poll_at_the_same_moment_read_a_mint_once(world):
    for who in range(6):
        world.mint(who)
    world.registry.add(program())
    world.registry.recent[AIRC] = program()
    world.engine._watch(AIRC, NOW)
    await asyncio.gather(world.engine.scan_deploys(1000), world.engine.poll_inscriptions())
    assert world.node.count("getTransaction") == 6


async def test_running_mint_is_told_as_a_mint_not_as_a_launch(world):
    for who in range(12):
        world.mint(who)
    world.registry.add(program())
    await world.scan()
    assert world.told == [("inscriptions", MINTING)]


async def test_old_deploy_is_watched_without_an_announcement(world):
    world.registry.add(program(deploy_ts=NOW - 3 * 86400, first_ts=NOW - 3 * 86400))
    await world.scan()
    assert world.alerts == []
    for who in range(10):
        world.mint(who)
    await world.poll()
    assert world.told == [("inscriptions", MINTING)]


async def test_ordinary_programs_are_neither_announced_nor_polled(world):
    world.registry.add(plain())
    await world.scan()
    await world.poll()
    assert world.alerts == [] and world.node.calls == []


async def test_watching_survives_a_restart(world):
    """Программы загружаются из базы, а не приходят из обхода заново."""
    world.registry.recent[AIRC] = program(deploy_ts=NOW - 86400)
    await world.scan()
    for who in range(10):
        world.mint(who)
    await world.poll()
    assert world.told == [("inscriptions", MINTING)]


# --- волна минта -----------------------------------------------------------------------------------------

async def test_fifth_recipient_makes_an_alert(world):
    """На эталоне пятый получатель за час — это 13:45:43, через три минуты после первого минта для всех."""
    world.registry.recent[AIRC] = program()
    await world.scan()
    for who in range(4):
        world.mint(who)
    await world.poll()
    assert world.alerts == []
    world.mint(4, number=12)
    await world.poll()
    [alert] = world.alerts
    assert (alert.value, alert.created_at) == (5, NOW + 120)
    assert alert.card.text()[-1] == "5 кошельков за час · 5 минтов · по 1000 airc"
    assert "Сайт: airc20.com" in alert.card.buttons


async def test_poll_reads_only_what_is_new(world):
    world.registry.recent[AIRC] = program()
    world.mint(1)
    await world.scan()
    world.mint(2)
    world.mint(3)
    await world.poll()
    assert world.node.count("getTransaction") == 3
    await world.poll()
    assert world.node.count("getTransaction") == 3


async def test_traded_program_without_mints_is_read_sparingly(world):
    """AIRC-20 разобрали, а торги внутри программы идут дальше. Читать по 30 транзакций в минуту — 43 тысячи запросов в сутки
    ни о чём: на этом живой запуск 23.12.2026 потратил три четверти своих."""
    world.registry.recent[AIRC] = program()
    await world.scan()
    for _ in range(4):
        for who in range(40):
            world.mint(who, name="airc_buy")                # та же программа, но не минт
        await world.poll()
    assert world.node.count("getTransaction") == 30 + 3 * 5         # первый опрос ещё не знает, что минта нет


async def test_mint_among_the_trades_is_read_in_full_again(world):
    world.registry.recent[AIRC] = program()
    await world.scan()
    read = []
    for name in ("airc_buy", "airc_mint", "airc_mint"):
        for who in range(40):
            world.mint(who, name=name)
        before = world.node.count("getTransaction")
        await world.poll()
        read.append(world.node.count("getTransaction") - before)
    assert read == [30, 5, 30]
    assert world.told == [("inscriptions", MINTING)]                # и о самом минте сказано сразу, по пяти


async def test_rush_is_sampled(world):
    world.registry.recent[AIRC] = program()
    await world.scan()
    for who in range(300):
        world.mint(who)
    await world.poll()
    assert world.node.count("getTransaction") == 30
    [alert] = world.alerts
    assert alert.value == 30 and "От 30 кошельков за час · около 300 минтов" in alert.card.text()[-1]


async def test_failed_transactions_are_not_read(world):
    world.registry.recent[AIRC] = program()
    await world.scan()
    for who in range(20):
        world.mint(who, ok=False)
    await world.poll()
    assert world.node.count("getTransaction") == 0


async def test_told_level_survives_a_restart(world):
    world.registry.recent[AIRC] = program()
    for who in range(12):
        world.mint(who)
    for _ in range(2):
        await world.restart().start()
        await world.scan()
        await world.poll()
        assert len(world.alerts) == 1                       # после перезапуска те же 12 человек — уже не новость


async def test_failure_of_one_program_does_not_stop_the_others(world):
    other = "9" * 43
    world.registry.recent.update({other: program(other), AIRC: program()})
    await world.scan()
    world.rows[other] = NodeError(-32602)
    for who in range(10):
        world.mint(who)
    await world.poll()
    assert world.told == [("inscriptions", MINTING)]


async def test_number_of_polled_programs_is_limited(world):
    """Текст инскрипции может положить в код кто угодно: сотня пустышек не должна съесть лимит узла."""
    for i in range(50):
        world.registry.recent[person(i)] = program(person(i), deploy_slot=i)
    await world.scan()
    await world.poll()
    asked = {params[0] for method, params in world.node.calls if method == "getSignaturesForAddress"}
    assert len(asked) <= world.config.inscriptions.max_programs
    assert person(49) in asked


async def test_program_that_mints_now_keeps_its_place(world):
    """Мест под опрос двадцать. Уступить должна заброшенная программа, а не та, где идёт минт, хоть она и старше."""
    world.config.inscriptions.max_programs = 2
    world.registry.recent[AIRC] = program(deploy_ts=NOW - 5 * 86400)
    world.registry.recent[HOLDEM] = program(HOLDEM, tick="old", deploy_ts=NOW - 4 * 86400)
    await world.scan()
    world.mint(1)
    await world.poll()
    world.registry.recent[COLLECTION] = program(COLLECTION, tick="new", deploy_ts=NOW)
    await world.scan()
    assert world.engine._watched.keys() == {AIRC, COLLECTION}


# --- выборка блоков --------------------------------------------------------------------------------------

async def test_block_reveals_a_program_without_text_in_its_code(world):
    """Программа собирает JSON на ходу, в байткоде его нет: увидели один минт — дальше считаем её точно."""
    raw = world.mint(1)
    await world.block(raw)
    for who in range(2, 11):
        world.mint(who)
    await world.poll()
    assert world.told == [("inscriptions", MINTING)] and world.alerts[0].value == 10


async def test_mints_seen_in_a_block_and_in_the_poll_count_once(world):
    world.registry.recent[AIRC] = program()
    await world.scan()
    raws = [world.mint(who, number=who) for who in range(10)]
    await world.block(*raws)
    assert world.alerts == []                               # их прочитает опрос
    await world.poll()
    assert world.alerts[0].card.text()[-1].startswith("10 кошельков за час · 10 минтов")


async def test_memo_inscriptions_are_weighed_by_the_sample(world, raw_txs):
    """Мемо-программой пользуется вся сеть, опросить её нельзя: каждый найденный минт — это примерно сорок."""
    def memo(who):
        raw = json.loads(json.dumps(raw_txs["memo_json"]["tx"]).replace("7pYQewCygX9wqMLzaNiJz8tkCSDpWDb8AidxBz5w1u4A",
                                                                        person(who)))
        message = raw["transaction"]["message"]
        [call] = [ins for ins in message["instructions"]
                  if message["accountKeys"][ins["programIdIndex"]] in MEMO_PROGRAMS]
        call["data"] = b58encode(b'{"p":"spl-20","op":"mint","tick":"sols","amt":"1000"}')
        return raw

    await world.block(*[memo(who) for who in range(10)])
    [alert] = world.alerts
    assert alert.contract == "spl-20:sols" and "Около 400 минтов" in alert.card.text()[-1]
    assert world.node.calls == []


@pytest.fixture
def call(raw_txs):
    """Вызов программы HOLDEM кошельком номер who."""
    text = json.dumps(raw_txs["airc_mint"]["tx"]).replace("airc-20 #5011", "ход").replace('\\"p\\"', "x").replace(AIRC, HOLDEM)
    return lambda who: json.loads(text.replace(PAYER, person(who)))


async def test_young_program_with_hits_is_checked(world, call):
    world.registry.recent[HOLDEM] = plain()
    for who in range(2):
        await world.block(call(who))
    assert world.inspector.asked == []
    await world.block(call(2))
    assert world.inspector.asked == [(HOLDEM, None)] and world.told == [("program_activity", HOLDEM)]


async def test_hopeless_programs_do_not_reach_the_check(world, call):
    """Старые и безымянные видны по байткоду: очередь и журнал отброшенных они не занимают."""
    world.registry.recent[HOLDEM] = plain(first_ts=0)
    for who in range(5):
        await world.block(call(who))
    assert world.inspector.asked == []


async def test_program_called_only_through_others_is_not_a_suspect(world, call):
    def through_a_router(who):
        raw = call(who)
        message, meta = raw["transaction"]["message"], raw["meta"]
        inner = message["instructions"].pop()               # HOLDEM теперь внутри вызова соседней программы
        meta["innerInstructions"] = [{"index": 0, "instructions": [inner]}]
        return raw

    world.registry.recent[HOLDEM] = plain()
    for who in range(5):
        await world.block(through_a_router(who))
    assert world.inspector.asked == []


async def test_silent_node_postpones_the_check(world, call):
    """Узел не ответил. Алерт без проверки не нужен, но и ждать следующей проверки десять минут нельзя."""
    world.registry.recent[HOLDEM] = plain()
    world.inspector.fail = True
    for who in range(3):
        await world.block(call(who))
    assert world.told == [] and len(world.inspector.asked) == 1
    world.inspector.fail = False
    await world.block(call(3))
    assert world.told == [("program_activity", HOLDEM)]


async def test_unknown_program_in_blocks_is_not_a_suspect(world, raw_txs):
    for _ in range(5):
        await world.block(raw_txs["pump_buy"]["tx"])
    assert world.inspector.asked == [] and world.alerts == []


async def test_inscription_program_has_no_second_alert_about_activity(world):
    world.registry.recent[AIRC] = program()
    await world.scan()
    for i in range(5):
        await world.block(world.mint(1, number=i))
    assert world.inspector.asked == []


async def test_unknown_mint_through_a_server_is_a_suspect(world, raw_txs):
    """Худший случай: ни в коде, ни в логе нет JSON, а платит за всех один кошелёк. Выдают только счета получателей."""
    world.registry.recent[HOLDEM] = plain()
    text = json.dumps(raw_txs["airc_mint"]["tx"]).replace("airc-20 #5011", "ход").replace('\\"p\\"', "x").replace(AIRC, HOLDEM)
    recipient = raw_txs["airc_mint"]["tx"]["transaction"]["message"]["accountKeys"][2]
    for who in range(3):
        await world.block(json.loads(text.replace(recipient, person(who))))
    assert world.inspector.asked == [(HOLDEM, None)]


async def test_inscription_program_seen_before_its_scan_ends_is_not_a_plain_burst(world, call):
    """Первый обход деплоев длится 15 минут, и программы попадают в учёт по одной, ещё до опроса."""
    world.registry.recent[HOLDEM] = plain(protocol="airc-20")
    for who in range(5):
        await world.block(call(who))
    assert world.inspector.asked == []


async def test_broken_transactions_do_not_stop_the_block(world):
    raw = world.mint(1)
    await world.block(None, {"transaction": {}}, raw)
    await world.poll()
    assert world.node.count("getTransaction") == 1


# --- коллекции Core --------------------------------------------------------------------------------------

def feed(world, *minted, every=5, address=COLLECTION, owner="auth"):
    for count in minted:
        world.clock.now += every
        world.engine.on_collection(int(world.clock()), address, CoreCollection(owner, "STICKVERSE", "uri", count, count))


async def test_mint_burst_goes_to_the_check(world):
    world.engine.on_feed_open(NOW - 1000)
    feed(world, *range(1, 21))
    await world.engine.drain()
    assert world.inspector.asked == [(COLLECTION, 20)] and world.told == [("mint_nft", COLLECTION)]


async def test_refused_mint_is_checked_again_after_growth(world):
    """На двадцатом минте разных кошельков 13. Минт быстрый: ждать 15 минут нельзя, проверка — по росту в полтора раза."""
    world.engine.on_feed_open(NOW - 1000)
    world.inspector.refuse = True
    feed(world, *range(1, 30), every=2)
    await world.engine.drain()
    assert world.inspector.asked == [(COLLECTION, 20)]
    world.inspector.refuse = False
    feed(world, *range(30, 60), every=2)
    await world.engine.drain()
    assert world.inspector.asked[1] == (COLLECTION, 35)     # 20 × 1.5 = 30, но не чаще раза в полминуты
    assert world.told[0] == ("mint_nft", COLLECTION)


async def steady(world):
    """30 штук за окно, 70 минут подряд; проверка успевает раз в пять минут."""
    world.engine.on_feed_open(NOW - 1000)
    for start in range(1, 421, 30):
        feed(world, *range(start, start + 30), every=10)
        await world.engine.drain()
    return len(world.inspector.asked)


async def test_steady_refused_mint_is_checked_twice_an_hour(world):
    """Проверка — это 16 запросов: без роста отказу хватает раза в полчаса."""
    world.inspector.refuse = True
    assert await steady(world) <= 4


async def test_told_mint_is_checked_every_ten_minutes(world):
    """OnFuzzy, 23.12.2026: девять десятых разобрали около 12:47 UTC, а сообщение об этом пришло в 13:12."""
    assert 6 <= await steady(world) <= 9


async def test_growth_swallowed_by_the_cooldown_does_not_postpone_the_next_check(world):
    """Рывок сразу после карточки: проверку глотает пауза между повторами, а дальше минт затихает и роста уже нет. Ждать
    полчаса нельзя: OnFuzzy 23.12.2026 разобрали на девять десятых в 12:47 UTC, а сказано об этом было в 13:12."""
    world.repeat_cooldown = 300
    world.engine = world.restart()
    world.engine.on_feed_open(NOW - 1000)
    feed(world, *range(1, 21))
    await world.engine.drain()                                  # карточка
    feed(world, *range(21, 34), every=3)
    await world.engine.drain()
    minted = 34
    assert len(world.inspector.asked) == 1
    while len(world.inspector.asked) == 1:
        feed(world, minted, minted + 1, every=7)
        await world.engine.drain()
        minted += 2
    assert world.clock() - NOW <= 720                           # карточка на сотой секунде и десять минут


async def test_owner_of_two_airdrops_is_left_alone_for_a_day(world):
    """23.12.2026 два хозяина разослали 44 коллекции спама, и на них ушло 429 из 517 проверок NFT."""
    world.engine.on_feed_open(NOW - 1000)
    world.inspector.airdrop = "spammer"
    for i in range(4):
        feed(world, *range(1, 21), address=person(i), owner="spammer")
        await world.engine.drain()
    feed(world, *range(1, 21), address=person(8), owner="artist")
    world.clock.now += 86400
    feed(world, *range(1, 21), address=person(5), owner="spammer")
    await world.engine.drain()
    assert [who for who, _ in world.inspector.asked] == [person(0), person(1), person(8), person(5)]


async def test_airdrops_in_the_name_of_another_do_not_silence_them(world):
    """Хозяином коллекции можно вписать кого угодно без его подписи: так заглушили бы настоящий минт чужой команды."""
    world.engine.on_feed_open(NOW - 1000)
    world.inspector.airdrop = "spammer"
    for i in range(3):
        feed(world, *range(1, 21), address=person(i), owner="team")
        await world.engine.drain()
    assert [who for who, _ in world.inspector.asked] == [person(0), person(1), person(2)]


def born(world, address, owner, name="AIRC Agents"):
    world.engine.on_collection(int(world.clock()), address, CoreCollection(owner, name, "uri", 0, 0))


async def test_new_collection_of_a_team_already_told_about(world):
    """AIRC Agents, 23.12.2026: коллекцию команда AIRC-20 завела в 14:59 UTC, а минт пошёл в 16:12."""
    world.engine.on_feed_open(NOW - 1000)
    born(world, person(1), "auth")
    await world.engine.drain()
    assert world.inspector.newborns == []                       # о хозяине ещё ничего не известно
    feed(world, *range(1, 21))
    await world.engine.drain()
    feed(world, 21)                                             # минт той же коллекции идёт дальше
    born(world, person(2), "auth")
    born(world, person(2), "auth")                              # счёт коллекции до минта меняется не раз
    born(world, person(3), "stranger")
    await world.engine.drain()
    assert world.inspector.newborns == [(person(2), "AIRC Agents", "STICKVERSE")]


async def test_team_is_remembered_after_a_restart_and_told_once(world):
    world.engine.on_feed_open(NOW - 1000)
    feed(world, *range(1, 21))
    await world.engine.drain()
    for _ in range(2):
        engine = world.restart()
        await engine.start()
        world.engine = engine
        born(world, person(2), "auth")
        await engine.drain()
    assert [address for address, *_ in world.inspector.newborns] == [person(2)]


async def test_factory_of_collections_is_not_a_team(world):
    """Сайт с открытками заводит по коллекции на рисунок: шесть за три минуты ночью 24.12.2026."""
    world.engine.on_feed_open(NOW - 1000)
    feed(world, *range(1, 21))
    for i in range(6):
        await world.engine.drain()
        born(world, person(i), "auth")
    await world.engine.drain()
    assert len(world.inspector.newborns) == 2


async def test_team_from_the_settings_is_known_at_once(world):
    """Волна AIRC-20 прошла до первого запуска монитора, карточки о ней не было."""
    world.config.mints.teams = {"airc-team": "AIRC-20"}
    world.engine = world.restart()
    await world.engine.start()
    born(world, person(1), "airc-team")
    await world.engine.drain()
    assert world.inspector.newborns == [(person(1), "AIRC Agents", "AIRC-20")]


async def test_owner_of_a_minted_inscription_is_a_team(world):
    world.registry.recent[AIRC] = program(authority="airc-team")
    await world.scan()
    for who in range(5):
        world.mint(who)
    await world.poll()
    born(world, person(200), "airc-team")
    await world.engine.drain()
    assert world.inspector.newborns == [(person(200), "AIRC Agents", "airc20")]


LAUNCHES = json.loads((FIXTURES / "launches.json").read_text(encoding="utf-8"))
BEAVERS_START = 1799679607                                  # 11.01.2027 15:00:07 UTC


@pytest.fixture
def pad(world):
    """Узел отдаёт все автоматы площадки разом."""
    known = [LAUNCHES[name] for name in ("THE BEAVERS", "units", "empty")]
    world.node.methods["getProgramAccounts"] = lambda _program, _config: [
        {"pubkey": machine["address"], "account": {"data": [machine["data"], "base64"]}} for machine in known]
    return world


async def test_launch_is_told_long_before_and_an_hour_before(pad):
    """units — 6 001 штука, но фаза одна: половина таких проектов не набирает и сотни минтов."""
    world, beavers = pad, (LAUNCHES["THE BEAVERS"]["address"], "THE BEAVERS", False)
    world.clock.now = BEAVERS_START - 10 * 86400
    for _ in range(2):
        await world.engine.scan_launches()
        await world.engine.drain()
    assert world.inspector.launches == [beavers]
    world.clock.now = BEAVERS_START - 3000
    for _ in range(2):
        await world.engine.scan_launches()
        await world.engine.drain()
    assert world.inspector.launches == [beavers, beavers]


@pytest.mark.parametrize("shift, told", [(3 * 86400, True), (-3 * 86400, True), (600, False)])
async def test_moved_start_is_told_again(pad, shift, told):
    """На карточке осталась бы неверная дата до самого напоминания. Сдвиг на минуты — не новость."""
    address, days = LAUNCHES["THE BEAVERS"]["address"], BEAVERS_START.to_bytes(8, "little")
    pad.clock.now = BEAVERS_START - 10 * 86400
    await pad.engine.scan_launches()
    await pad.engine.drain()
    raw = base64.b64decode(LAUNCHES["THE BEAVERS"]["data"]).replace(days, (BEAVERS_START + shift).to_bytes(8, "little"))
    pad.node.methods["getProgramAccounts"] = lambda _program, _config: [
        {"pubkey": address, "account": {"data": [base64.b64encode(raw).decode(), "base64"]}}]
    for _ in range(2):
        pad.clock.now += 3600
        await pad.engine.scan_launches()
        await pad.engine.drain()
    assert pad.inspector.launches == [(address, "THE BEAVERS", False), *[(address, "THE BEAVERS", True)] * told]


@pytest.mark.parametrize("left", [-60, 46 * 86400])
async def test_started_and_distant_launches_are_not_news(pad, left):
    """Дата через годы — заглушка: старт ещё не назначен."""
    pad.clock.now = BEAVERS_START - left
    await pad.engine.scan_launches()
    await pad.engine.drain()
    assert pad.inspector.launches == []


async def test_small_launch_is_not_news(pad):
    pad.config.launches.min_supply = 1112                       # у THE BEAVERS 1 111 штук
    pad.clock.now = BEAVERS_START - 86400
    await pad.engine.scan_launches()
    await pad.engine.drain()
    assert pad.inspector.launches == []


async def test_mint_does_not_wait_for_a_check_of_another_signal(world, call):
    """23.12.2026 две коллекции ждали вердикта около четырёх минут: очередь занимали проверки сборов на адрес."""
    world.inspector.busy = asyncio.Event()
    world.registry.add(plain())
    await world.engine.scan_deploys(1000)
    world.engine.on_feed_open(NOW - 1000)
    sending = asyncio.create_task(world.engine.run_alerts())
    try:
        for who in range(3):
            await world.engine.on_block(Block(slot=1, ts=int(world.clock()), transactions=[call(who)]))
        await asyncio.sleep(0.05)
        feed(world, *range(1, 21))
        await asyncio.sleep(0.05)
        assert world.told == [("mint_nft", COLLECTION)]
    finally:
        sending.cancel()


async def test_quiet_collection_is_ignored(world):
    world.engine.on_feed_open(NOW - 1000)
    feed(world, 1, 2, 3)
    await world.engine.drain()
    assert world.inspector.asked == []


async def test_mint_is_checked_again_when_the_node_was_silent(world):
    world.engine.on_feed_open(NOW - 1000)
    world.inspector.fail = True
    feed(world, *range(1, 21))
    await world.engine.drain()
    world.inspector.fail = False
    feed(world, 21)
    await world.engine.drain()
    assert world.told == [("mint_nft", COLLECTION)]


# --- давка за газ --------------------------------------------------------------------------------------------

TOPU = "6WTgf5Gt3SHuJeHtxsHuniRMdu2kAAVJLYAcG3nTpxj4"
LAUNCHPAD = "CMZYPASGWeTz7RNGHaRJfCq2XQ5pYK6nDvVQxzkH51zb"


@pytest.fixture
def rush(world, raw_txs):
    """Блок, где people кошельков минтят TOPU и доплачивают по extra лампортов."""
    def crowd(people=12, extra=3_000_000, *, name="core_race_mint"):
        found = []
        for who in range(people):
            raw = json.loads(json.dumps(raw_txs[name]["tx"]))
            raw["transaction"]["message"]["accountKeys"][0] = person(who)
            raw["meta"]["fee"] = 15_000 + extra
            found.append(raw)
        return found
    return crowd


@pytest.fixture
async def usual(world, raw_txs):
    """Монитор уже знает, сколько обычно доплачивает сеть."""
    for _ in range(3):
        await world.block(raw_txs["jito_tip"]["tx"])


async def test_rush_that_lifts_the_fees_makes_an_alert(world, rush, usual):
    await world.block(*rush())
    assert world.told == [("gas_spike", TOPU)]
    assert (world.inspector.spikes[0].payers, world.alerts[0].metric) == (12, "ratio")


async def test_failed_attempts_count_too(world, rush, usual):
    """30.09.2026, 21:00 UTC: 33 997 транзакций из 35 904 кончились ошибкой, и заплатили за скорость все."""
    await world.block(*rush(name="core_race_failed"))
    assert world.told == [("gas_spike", LAUNCHPAD)]


async def test_collection_found_by_the_check_leads_the_race_from_then_on(world, rush, usual):
    world.inspector.collection = TOPU
    await world.block(*rush(name="core_race_failed"))
    await world.block(*rush(extra=30_000_000))
    assert world.told == [("gas_spike", LAUNCHPAD), ("gas_spike", TOPU)]
    assert len({spike.began for spike in world.inspector.spikes}) == 1


async def test_hotter_race_is_told_without_waiting_for_the_cooldown(world, rush, raw_txs):
    """Между повторами остальных сигналов — пять минут, а давка к этому времени уже кончилась."""
    world.repeat_cooldown = world.config.alerts.repeat_cooldown_sec
    world.restart()
    for _ in range(3):
        await world.block(raw_txs["jito_tip"]["tx"])
    await world.block(*rush(extra=300_000))
    await world.block(*rush())
    assert world.told == [("gas_spike", TOPU)] * 2


async def test_gas_signal_can_be_turned_off(world, rush, usual):
    world.config.gas.enabled = False
    await world.block(*rush())
    assert world.told == []


async def test_race_does_not_wait_for_a_slow_check(world, rush, usual, call):
    """Проверка программы читает до 15 транзакций и на лимитах узла тянется секунд двадцать. Минт столько не ждёт."""
    world.inspector.busy = asyncio.Event()
    world.registry.add(plain())
    await world.engine.scan_deploys(1000)
    sending = asyncio.create_task(world.engine.run_alerts())
    try:
        for who in range(3):
            await world.engine.on_block(Block(slot=1, ts=int(world.clock()), transactions=[call(who)]))
        await asyncio.sleep(0.05)
        assert world.inspector.asked == [(HOLDEM, None)] and world.told == []
        await world.engine.on_block(Block(slot=2, ts=int(world.clock()), transactions=rush()))
        await asyncio.sleep(0.05)
        assert world.told == [("gas_spike", TOPU)]
        world.inspector.busy.set()
        await asyncio.sleep(0.05)
        assert world.told[1:] == [("program_activity", HOLDEM)]
    finally:
        sending.cancel()


async def test_state_tells_the_usual_fees(world, rush, usual):
    assert "сеть доплачивает 0.00000302 SOL за блок" in world.engine.state


# --- сбор платежами на один адрес ----------------------------------------------------------------------------

BOME, BOME_PAYER = "6jfC9p4jzTBTGpMrbR8H464kNo1SBGNCW17oDETzSJrf", "AbEV4aYRVHPj2gk4xUJ3pfUyXQ8mF9H6wJfbL2m85Jji"
FIGHT, FIGHT_ACCOUNT = "3TiAJNCa97K591JfhigpenXKHjBn6pQ3B66Jj4AiwFdj", "F2dpFyfnK5cyuBtWXeEtVuK69sGv15uJrauSaxiJWA4H"
FIGHT_PAYER = "2xJqwwZZF7Jr74hPQgieN7c6exVEHnYMeiE6yKSPxJ2j"


@pytest.fixture
def pay(raw_txs):
    """Платёж кошелька номер who: 0.5 SOL на адрес BOME или 50 USDC за FIGHT Pass."""
    sol, usdc = (json.dumps(raw_txs[name]["tx"]) for name in ("pay_sol", "pay_usdc_x402"))
    return lambda who, token=False: json.loads(
        usdc.replace(FIGHT_PAYER, person(who)) if token else sol.replace(BOME_PAYER, person(who)))


async def test_third_payer_sends_the_address_to_the_check(world, pay):
    for who in range(3):
        assert world.inspector.sales == []
        await world.block(pay(who))
    assert world.inspector.sales == [(BOME, BOME, 3)] and world.told == [("identical_deposits", BOME)]


async def test_sale_in_a_token_is_told_by_the_wallet(world, pay):
    """История платежей лежит у счёта токена, а знают люди кошелёк."""
    for who in range(3):
        await world.block(pay(who, token=True))
    assert world.inspector.sales == [(FIGHT, FIGHT_ACCOUNT, 3)] and world.told == [("identical_deposits", FIGHT)]


async def test_refused_sale_is_checked_again_after_growth(world, pay):
    """На третьем платеже из выборки настоящих бывает и шестьдесят, а порог — сто."""
    world.inspector.refuse = True
    for who in range(4):
        await world.block(pay(who))
    assert [payments for *_, payments in world.inspector.sales] == [3]
    world.inspector.refuse = False
    await world.block(pay(4), after=30)
    assert [payments for *_, payments in world.inspector.sales] == [3, 5]
    assert world.told == [("identical_deposits", BOME)]


async def test_small_sale_is_counted_again_without_new_payments_in_the_sample(world, pay):
    """FIGHT Pass, сдвиг выборки 7: в 10:15 платежей было 61, в 10:20 — уже 100, а новый в выборку попал в 10:37."""
    world.inspector.again_sec = 300
    for who in range(3):
        await world.block(pay(who, token=True))
    await world.block(after=290)
    assert len(world.inspector.sales) == 1
    world.inspector.again_sec = None
    await world.block(after=10)
    assert len(world.inspector.sales) == 2 and world.told == [("identical_deposits", FIGHT)]


async def test_sale_is_checked_again_when_the_node_was_silent(world, pay):
    """Через минуту, а не в следующем же блоке: упавший узел такими повторами не поднять."""
    world.inspector.fail = True
    for who in range(3):
        await world.block(pay(who, token=True))
    world.inspector.fail = False
    await world.block(after=50)
    assert len(world.inspector.sales) == 1
    await world.block(after=10)
    assert len(world.inspector.sales) == 2 and world.told == [("identical_deposits", FIGHT)]


async def test_broken_check_does_not_send_a_bare_address(world, pay, caplog):
    """Конвейер алертов считает, что алерт важнее подробностей, но здесь без проверки это просто чей-то адрес."""
    world.inspector.broken = True
    for who in range(3):
        await world.block(pay(who))
    assert len(world.inspector.sales) == 1 and world.told == []
    assert "ошибка в коде проверки" in caplog.text


async def test_dust_never_reaches_the_check(world, pay):
    world.config.sales.min_sol = 0.6
    world.restart()
    for who in range(5):
        await world.block(pay(who))
    assert world.inspector.sales == []


async def test_sales_signal_can_be_turned_off(world, pay):
    world.config.sales.enabled = False
    for who in range(5):
        await world.block(pay(who))
    assert world.inspector.sales == []

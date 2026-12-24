"""Проверка сбора запросами: новый ли это поток, люди ли платят, почём и сколько уже на адресе."""

from __future__ import annotations

import base64
import json

import pytest

from monitor.alerts.pipeline import SuppressAlert
from monitor.models import Alert
from solmon.base58 import b58encode
from solmon.detectors.sales import Sale, TooEarly
from solmon.inspector import Inspector
from solmon.payments import SOL, USDC
from solmon.rpc import RpcFailed, SolanaRpc
from solmon.settings import load_config
from solmon.tests.fakes import FakeClock, HttpStatus

NOW = 1762857137                        # 11.11.2025 10:32:17 UTC, полчаса от начала продажи FIGHT Pass
HOUR, DAY = 3600, 86400
FIGHT, FIGHT_ACCOUNT = "3TiAJNCa97K591JfhigpenXKHjBn6pQ3B66Jj4AiwFdj", "F2dpFyfnK5cyuBtWXeEtVuK69sGv15uJrauSaxiJWA4H"
FIGHT_PAYER = "2xJqwwZZF7Jr74hPQgieN7c6exVEHnYMeiE6yKSPxJ2j"
BOME, BOME_PAYER = "6jfC9p4jzTBTGpMrbR8H464kNo1SBGNCW17oDETzSJrf", "AbEV4aYRVHPj2gk4xUJ3pfUyXQ8mF9H6wJfbL2m85Jji"
X402 = Sale(account=FIGHT_ACCOUNT, recipient=FIGHT, token=USDC, payments=3)
PRESALE = Sale(account=BOME, recipient=BOME, token=SOL, payments=3)


def person(i: int) -> str:
    return b58encode(bytes([7]) * 30 + bytes([i // 256, i % 256]))


@pytest.fixture
async def world(nodes, session, raw_txs):
    class World:
        def __init__(self, node):
            self.node, self.urls = node, [node.url]
            self.history: list[dict] = []               # подписи счёта, новые первыми
            self.paid: dict[str, dict] = {}
            self.born = lambda who: NOW - 40 * DAY - who * 7 * HOUR
            self.past = lambda who: 150                 # сколько транзакций было у плательщика
            self.balance: int | None = 8_850_000_000
            node.methods.update(getSignaturesForAddress=self.signatures, getAccountInfo=self.account,
                                getTransaction=lambda signature, _config: self.paid[signature](),
                                getFirstAvailableBlock=lambda: 0)

        def signatures(self, address, config):
            if address not in (FIGHT_ACCOUNT, BOME):
                who = next(i for i in range(3000) if person(i) == address)
                rows = [{"signature": "ещё", "slot": 1, "blockTime": NOW - 60, "err": None}] * (self.past(who) - 1)
                return [*rows, {"signature": "первая", "slot": 1, "blockTime": self.born(who), "err": None}][:config["limit"]]
            start = next((i + 1 for i, row in enumerate(self.history) if row["signature"] == config.get("before")), 0)
            return self.history[start:start + config["limit"]]

        def account(self, _address, config):
            if self.balance is None:
                raise HttpStatus(500)
            token = config["dataSlice"] == {"offset": 64, "length": 8}          # остаток в счёте токена, аренда рядом
            data = self.balance.to_bytes(8, "little") if token else b""
            return {"value": {"owner": "o", "space": 0, "lamports": 2_039_280 if token else self.balance,
                              "data": [base64.b64encode(data).decode(), "base64"]}}

        def pays(self, count, amount, *, every=8, people=None, start=NOW, kind=USDC, change=lambda raw: raw):
            """count платежей назад от start, по одному в every секунд; amount — сумма или функция от номера."""
            for i in range(count):
                signature, sender = f"п{len(self.history)}", person(i % people if people else i)
                value = round((amount(i) if callable(amount) else amount) * (1e6 if kind == USDC else 1e9))
                self.history.append({"signature": signature, "slot": 1, "blockTime": start - i * every, "err": None})
                self.paid[signature] = lambda sender=sender, value=value: change(self._raw(kind, sender, value))

        def before(self, count, *, end, every):
            """Прежняя жизнь адреса: читать эти транзакции не должны."""
            self.history += [{"signature": f"б{len(self.history)}-{i}", "slot": 1, "blockTime": end - i * every,
                              "err": None} for i in range(count)]

        def _raw(self, kind, sender, value):
            token = kind == USDC
            text = json.dumps(raw_txs["pay_usdc_x402" if token else "pay_sol"]["tx"])
            raw = json.loads(text.replace(FIGHT_PAYER if token else BOME_PAYER, sender))
            call, meta = raw["transaction"]["message"]["instructions"][2], raw["meta"]
            if token:
                call["data"] = b58encode(b"\x0c" + value.to_bytes(8, "little") + b"\6")
                was = int(meta["preTokenBalances"][1]["uiTokenAmount"]["amount"])
                meta["postTokenBalances"][1]["uiTokenAmount"]["amount"] = str(was + value)
            else:
                call["data"] = b58encode(b"\2\0\0\0" + value.to_bytes(8, "little"))
                meta["postBalances"][1] = meta["preBalances"][1] + value
            return raw

        async def check(self, sale=X402):
            config, clock = load_config(), FakeClock()
            cfg = config.sales                          # свои пороги: правка config.yaml тесты не роняет
            cfg.window_sec, cfg.min_payments, cfg.sample_txs, cfg.ratio, cfg.min_people = HOUR, 100, 20, 10, 0.6
            rpc = SolanaRpc(session, self.urls, clock=clock, sleep=clock.sleep)
            sent = Alert(chain="solana", signal="identical_deposits", contract=sale.recipient, created_at=NOW,
                         bucket_start=NOW // 300 * 300)
            await Inspector(rpc, None, None, None, None, config, None).sale(sent, sale)
            return sent

    node = await nodes()
    return World(node)


async def test_x402_sale_gets_a_full_card(world):
    """FIGHT Pass: 186 платежей за первые 25 минут. До этого — две пробы за девять дней."""
    world.pays(186, 50)
    world.before(2, end=NOW - 9 * DAY, every=HOUR)
    sent = await world.check()
    assert sent.card.title == "186 платежей по 50 USDC"
    assert sent.card.text() == [
        "На один адрес за 24 мин · 20 из 20 проверенных — разные кошельки",
        "На адресе сейчас 8.85K USDC",
        "Комиссию платят не сами кошельки, похоже на x402",
    ]
    assert list(sent.card.buttons) == ["x402scan", "Искать в X", "Адрес"]
    assert (sent.value, sent.card.stage, len(sent.tx_hashes)) == (186, 0, 3)
    assert world.node.count("getTransaction") == 20


async def test_wallets_that_pay_their_own_fee_are_not_x402(world):
    def own_fee(raw):
        message = raw["transaction"]["message"]
        message["accountKeys"][:2] = message["accountKeys"][1::-1]          # плательщик комиссии — первый счёт
        message["instructions"][2]["accounts"][3] = 0
        return raw
    world.pays(186, 50, change=own_fee)
    sent = await world.check()
    assert "x402scan" not in sent.card.buttons and not any("x402" in text for text in sent.card.text())


async def test_presale_without_a_price_shows_the_range(world):
    """BOME: «No exact price». Суммы разные, но круглые, а кошелёк заведён под сбор."""
    sums = [2, 0.5, 1, 0.1, 11, 0.34, 2.7, 12, 0.98, 0.25]
    world.pays(150, lambda i: sums[i % 7], every=20, kind=SOL)
    world.balance = 312_400_000_000
    sent = await world.check(PRESALE)
    assert sent.card.title == "150 платежей по 0.1–11 SOL"
    assert "На адресе сейчас 312 SOL" in sent.card.text()
    assert list(sent.card.buttons) == ["Искать в X", "Адрес"]


async def test_several_pieces_at_once_are_told(world):
    world.pays(200, lambda i: 50 * (1 + (i // 10 % 4 == 3)))        # каждый четвёртый берёт две
    sent = await world.check()
    assert sent.card.title == "200 платежей по 50 USDC ×1–2"
    assert any(text.startswith("Чаще всего ×1 (") for text in sent.card.text())


async def test_too_few_payments_are_dropped_without_reading_them(world):
    world.pays(60, 50)
    with pytest.raises(TooEarly, match="60 транзакций за час, порог 100"):
        await world.check()
    assert [method for method, _ in world.node.calls] == ["getSignaturesForAddress"]


@pytest.mark.parametrize("count, wait", [(90, 200), (60, 300), (10, 1800), (0, 1800)])
async def test_the_farther_the_threshold_the_later_the_recount(world, count, wait):
    world.pays(count, 50)
    with pytest.raises(TooEarly) as refused:
        await world.check()
    assert refused.value.again_sec == wait


async def test_failed_transactions_do_not_hide_the_payments(world):
    """Две сотни свежих подписей — одни неудачи: до порога ещё не досчитали, а не мало."""
    world.pays(150, 50, every=20)
    failed = [{"signature": f"н{i}", "slot": 1, "blockTime": NOW, "err": {}} for i in range(250)]
    world.history[:0] = failed
    assert (await world.check()).value == 150


async def test_service_is_dropped_without_reading_its_payments(world):
    """Гача и пополнения: 200 платежей в час по круглой цене, и вчера, и неделю назад."""
    world.pays(200, 50, every=18)
    world.before(6000, end=NOW - HOUR, every=18)
    with pytest.raises(SuppressAlert, match="как обычно: 200 за час, а раньше 200"):
        await world.check()
    assert world.node.count("getTransaction") == 0


async def test_endless_flow_is_a_service_too(world):
    world.before(6000, end=NOW, every=0)
    with pytest.raises(SuppressAlert, match="больше 5\u00a0000 транзакций за час"):
        await world.check()
    assert world.node.count("getTransaction") == 0


async def test_steady_presale_is_news_for_two_days(world):
    """BOME собирал сутки ровным темпом. Рост за час там не виден, но до сбора адрес был пуст."""
    world.pays(200, 0.5, every=18, kind=SOL)
    world.before(2800, end=NOW - HOUR, every=20)
    sent = await world.check(PRESALE)
    assert sent.card.text()[0].startswith("На один адрес за час, началось 16 ч 33 мин назад")


async def test_old_wallet_that_woke_up_is_news(world):
    """Кошелёк проекта жил и раньше: 12 транзакций в час, а сейчас 160."""
    world.pays(160, 50, every=20)
    world.before(740, end=NOW - HOUR, every=300)
    sent = await world.check()
    assert sent.card.text()[0].startswith("На один адрес за час, обычно 12 ·")


async def test_address_with_a_past_is_judged_by_its_pace(world):
    """Треть платежей старше двух дней: адрес уже жил, и ровный поток на нём — не новость."""
    world.pays(180, 50, every=20)
    world.before(720, end=NOW - HOUR, every=20)
    world.before(450, end=NOW - 3 * DAY, every=60)
    with pytest.raises(SuppressAlert, match="180 за час, а раньше 180"):
        await world.check()


async def test_taking_the_money_out_is_not_a_payment(world):
    """Автор уводит собранное, пока сбор идёт: среди подписей адреса есть и это."""
    def out(raw):
        call = raw["transaction"]["message"]["instructions"][2]
        call["accounts"] = call["accounts"][::-1]
        meta = raw["meta"]
        meta["preBalances"][1], meta["postBalances"][1] = meta["postBalances"][1], meta["preBalances"][1]
        return raw
    world.pays(200, 0.5, kind=SOL)
    for i, signature in enumerate(list(world.paid)):
        if i // 10 % 4 == 3:                            # каждая четвёртая из прочитанных
            world.paid[signature] = lambda make=world.paid[signature]: out(make())
    sent = await world.check(PRESALE)
    assert sent.card.title == "Около 150 платежей по 0.5 SOL"
    assert "15 из 15 проверенных" in sent.card.text()[0]


async def test_growth_of_a_service_is_not_enough(world):
    """mmENU6…: пополнения приложения, раз в неделю вчетверо больше обычного."""
    world.pays(160, 50, every=20)
    world.before(4000, end=NOW - HOUR, every=100)
    with pytest.raises(SuppressAlert, match="160 за час, а раньше 36"):
        await world.check()


async def test_dust_does_not_inflate_the_count(world):
    """На адрес SLERF рассылали пыль: из 2 211 транзакций за час платежей была треть."""
    world.pays(600, lambda i: 0.1 if i % 7 < 2 else 0.000001, every=5, kind=SOL)
    sent = await world.check(PRESALE)
    assert sent.card.title.startswith("Около ") and 170 <= sent.value <= 230


async def test_sale_hidden_among_dust_is_recounted_soon(world):
    """SLERF, 15.03.2024 21:59: из 115 транзакций платежей было около 80, до порога оставалось минут пять."""
    world.pays(260, lambda i: 0.1 if i % 7 < 2 else 0.000001, every=5, kind=SOL)
    with pytest.raises(TooEarly, match="около 65 платежей за час, порог 100") as refused:
        await world.check(PRESALE)
    assert refused.value.again_sec == 276


async def test_dust_alone_is_not_a_sale(world):
    world.pays(300, lambda i: 0.1 if i % 11 == 0 else 0.000001, every=5, kind=SOL)
    with pytest.raises(SuppressAlert, match="платежей среди 20 проверенных транзакций 2"):
        await world.check(PRESALE)


async def test_few_wallets_paying_again_and_again_are_dropped(world):
    world.pays(300, 50, people=4)
    with pytest.raises(SuppressAlert, match="4 разных кошелька на 20 проверенных платежей"):
        await world.check()


async def test_farm_is_known_by_the_birthday_of_its_wallets(world):
    """2wPsp7…, 22.12.2026: по 100–500 USDT от сотен кошельков, а созданы они за две минуты."""
    world.pays(300, 100)
    world.born = lambda who: NOW - 5 * HOUR + who % 120
    with pytest.raises(SuppressAlert, match="ферма: 10 из 10 проверенных кошельков созданы пачками"):
        await world.check()


async def test_farm_made_in_several_batches(world):
    """BPSM7w…, 23.12.2026: 369 раз по 20 USDT, а кошельки созданы тремя партиями — 61, 72 и 73 дня назад."""
    world.pays(300, 20)
    world.born = lambda who: NOW - (61, 72, 73)[who % 3] * DAY + who % 60
    with pytest.raises(SuppressAlert, match="ферма: 10 из 10"):
        await world.check()


async def test_wallets_made_during_one_day_are_people(world):
    """Приложение завело кошельки своим новым пользователям: дни рождения близко, но не в одну минуту."""
    world.pays(300, 100)
    world.born = lambda who: NOW - 20 * DAY + who * 60
    assert (await world.check()).value == 300


async def test_empty_wallets_are_not_people(world):
    """8FnDse…, 23.12.2026: биржа собирает деньги со своих адресов для пополнения. Им по два года, а транзакций 31–49."""
    world.pays(300, 10)
    world.born, world.past = lambda who: NOW - 700 * DAY - who * HOUR, lambda who: 31 + who % 19
    with pytest.raises(SuppressAlert, match="живых кошельков 0 из 10"):
        await world.check()


async def test_busy_wallets_of_yesterday_are_not_people(world):
    """2wPsp7…: за сутки по 126 транзакций у каждого. Делать транзакции ферма умеет, прошлого у неё нет."""
    world.pays(300, 100)
    world.born, world.past = lambda who: NOW - 33 * HOUR + who * 60, lambda who: 126
    with pytest.raises(SuppressAlert, match="живых кошельков 0 из 10"):
        await world.check()


async def test_trader_whose_page_ends_the_same_day_is_a_person(world):
    """Узел отдаёт последнюю тысячу транзакций. Если она набралась за день, возраст кошелька неизвестен: конец страницы —
    не день рождения. Но живой он точно."""
    world.pays(300, 0.5, kind=SOL)
    world.born, world.past = lambda who: NOW - DAY, lambda who: 1000
    assert (await world.check(PRESALE)).value == 300


PRESALE_SUMS = [2, 0.5, 1, 0.1, 11, 0.34, 2.7]


@pytest.mark.parametrize("priced, active, passes", [(True, 2, True), (True, 1, False), (False, 5, True), (False, 4, False)])
async def test_how_many_active_wallets_are_enough(world, priced, active, passes):
    """FIGHT Pass брали и с почти пустых кошельков: живых там 15 из 33. На предпродажи без цены шлют люди: у BOME и SLERF
    живых 38 из 43, а у 8FnDse… ночью, когда суммы похожи на круглые, — двое из 42."""
    world.pays(300, 50 if priced else lambda i: PRESALE_SUMS[i % 7], kind=USDC if priced else SOL)
    seen = []
    def past(who):
        if who not in seen:
            seen.append(who)
        return 1000 if seen.index(who) < active else 13
    world.past = past
    sale = X402 if priced else PRESALE
    if passes:
        assert (await world.check(sale)).value == 300
    else:
        with pytest.raises(SuppressAlert, match=f"живых кошельков {active} из 10"):
            await world.check(sale)


def without_budget(raw):
    message = raw["transaction"]["message"]
    message["instructions"] = message["instructions"][2:]
    return raw


async def test_shop_that_pays_the_fees_of_its_buyers_is_a_sale(world):
    """Gacha: комиссию за покупателя платит приложение, и это не x402. Деньги чужие, толпа настоящая."""
    world.pays(300, 25, change=without_budget)
    sent = await world.check()
    assert sent.value == 300 and "x402scan" not in sent.card.buttons
    assert not any("x402" in text for text in sent.card.text())


@pytest.mark.parametrize("direct, named", [(4, True), (5, False)])
async def test_few_direct_payments_do_not_hide_x402(world, direct, named):
    """Кто-то всегда пошлёт деньги руками: x402 узнаётся по большинству."""
    world.pays(20 * 8, 50)
    read = [signature for i, signature in enumerate(world.paid) if i % 8 == 0]
    for signature in read[:direct]:
        world.paid[signature] = lambda make=world.paid[signature]: without_budget(make())
    assert ("x402scan" in (await world.check()).card.buttons) is named


async def test_one_old_wallet_does_not_hide_the_farm(world):
    world.pays(300, 100)
    known, oldest = world.born, []
    def born(who):
        oldest.append(who)
        return known(who) if who == oldest[0] else NOW - 5 * HOUR + who % 120
    world.born = born
    with pytest.raises(SuppressAlert, match="ферма: 9 из 10"):
        await world.check()


async def test_uneven_sums_are_not_a_sale(world):
    """Биржа собирает депозиты: 35.86, 63.77, 133.39 USDT."""
    world.pays(200, lambda i: 10.0137 + i * 1.1301)
    with pytest.raises(SuppressAlert, match="суммы неровные"):
        await world.check()


async def test_income_from_trades_is_not_a_sale(world, raw_txs):
    """На кошелёк трейдера деньги приходят в основном обменами: оплата — только часть притока."""
    def swap(raw):
        raw["transaction"]["message"]["instructions"].append(
            {"accounts": [], "data": "1", "programIdIndex": 0, "stackHeight": 1})
        return raw
    world.pays(200, 50)
    trades = iter(range(10_000))
    plain = dict(world.paid)
    world.paid = {signature: (lambda make=make: swap(make()) if next(trades) % 2 else make())
                  for signature, make in plain.items()}
    with pytest.raises(SuppressAlert, match="суммы неровные или приток смешанный"):
        await world.check()


async def test_unknown_balance_is_left_out(world):
    world.pays(186, 50)
    world.balance = None
    sent = await world.check()
    assert not any("На адресе" in text for text in sent.card.text())


@pytest.fixture
async def forgetful(world, nodes):
    """Первым отвечает узел с короткой памятью: PublicNode хранит часов тридцать и о прежнем молчит."""
    node, edge = await nodes(), NOW - 30 * HOUR
    def signatures(address, config):
        rows = [row for row in world.signatures(address, config) if row["blockTime"] > edge]
        return rows or [{"signature": "край", "slot": 1, "blockTime": edge, "err": None}]
    node.methods.update(world.node.methods, getSignaturesForAddress=signatures,
                        getFirstAvailableBlock=lambda: 484_282_814)
    world.urls = [node.url, world.node.url]


async def test_short_memory_of_a_node_does_not_make_a_service_new(world, forgetful):
    world.pays(150, 50, every=24)
    world.before(4500, end=NOW - HOUR, every=60)                # трое суток ровного потока, а узел видит двое неполных
    with pytest.raises(SuppressAlert, match="150 за час, а раньше 60"):
        await world.check()


async def test_short_memory_of_a_node_does_not_make_people_a_farm(world, forgetful):
    world.pays(186, 50)
    assert (await world.check()).value == 186


async def test_half_read_sample_is_the_nodes_fault(world):
    """SLERF на перегруженном узле: прочитано 7 транзакций из 20, платежей в них 4. О сборе это не говорит ничего."""
    world.pays(186, 50)
    world.paid = {signature: make if i < 30 else lambda: None for i, (signature, make) in enumerate(world.paid.items())}
    with pytest.raises(RpcFailed, match="прочитано 4 из 20"):
        await world.check()


async def test_silent_node_is_not_a_refusal(world):
    """Отказ узла — не отказ по существу: проверка должна повториться."""
    world.node.methods["getSignaturesForAddress"] = lambda *_: (_ for _ in ()).throw(HttpStatus(500))
    with pytest.raises(RpcFailed):
        await world.check()

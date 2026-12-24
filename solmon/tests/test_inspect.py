"""Проверка подозрения запросами: толпа ли минтит, почём, есть ли рынок; люди ли пришли в программу."""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import random

import pytest
from aiohttp import ClientResponseError

from monitor.alerts.pipeline import SuppressAlert
from monitor.models import Alert
from solmon.base58 import b58encode
from solmon.core_nft import CoreCollection
from solmon.detectors.gas import CALL, INSCRIPTION, NFT, GasSpike
from solmon.detectors.mints import Airdrop, MintBurst
from solmon.inspector import Inspector
from solmon.launchpad import PROGRAM, Launch, Page, Phase, supply_in
from solmon.metadata import Metadata
from solmon.parse import Instruction, parse_tx
from solmon.programs import ProgramInfo
from solmon.rpc import RpcFailed, SolanaRpc
from solmon.settings import load_config
from solmon.store import SolStore
from solmon.tests.conftest import FIXTURES
from solmon.tests.fakes import FakeClock, HttpStatus
from solmon.volt import Listing

STICKVERSE = "36QPLjo8EtXBcMwhZQ1dz458dTUzvBYHeXQDj7Pr5GNx"
MINTER, ASSET = "3Ce8XSynFTwvExAaXmhQ6pH5ZcHdYyfZjtZjcRD1g3ox", "CnQpHkSKRNHAPkmdLrvFXngc3fCPLaFS2xxweGHPXxt7"
AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"
NOW = 1797980000


def address(i: int, kind: int = 7) -> str:
    return b58encode(bytes([kind]) * 30 + bytes([i // 256, i % 256]))


class Market:
    def __init__(self, listing=None):
        self.listing, self.asked, self.refusal = listing, [], None

    async def collection(self, address):
        self.asked.append(address)
        if self.refusal is not None:
            raise self.refusal
        return self.listing


class Files:
    def __init__(self, found=None):
        self.found = found

    async def read(self, _uri):
        return self.found


class Pad:
    found = refusal = None

    async def page(self, _collection):
        if self.refusal is not None:
            raise self.refusal
        return self.found


class Registry:
    def __init__(self, info=None):
        self.info = info

    async def with_first_deploy(self, _program):
        return self.info


@pytest.fixture
async def store():
    opened = await SolStore.open("sqlite:///:memory:")
    yield opened
    await opened.close()


@pytest.fixture
async def world(nodes, session, store, raw_txs):
    """Коллекция, которую минтят через Candy Guard: по умолчанию 30 минтов за пять минут, каждый — новый кошелёк."""

    class World:
        def __init__(self, node):
            self.node, self.rows, self.txs = node, [], {}
            self.pad = Pad()
            self.market, self.files, self.registry = Market(Listing("STICKVERSE", floor=0.15, volume_7d=12)), \
                Files(), Registry()
            machine = json.loads((FIXTURES / "core_accounts.json").read_text(encoding="utf-8"))["candy_machine"]
            node.methods.update(
                getSignaturesForAddress=lambda _a, config: self.rows[:config["limit"]],
                getTransaction=lambda signature, _config: self.txs[signature],
                getAccountInfo=lambda _a, _config: {"value": {"owner": "o", "space": 652,
                                                              "data": [machine["data"], "base64"]}})

        def mints(self, people, *, name="core_guard_mint", every=10, per_person=1, start=NOW - 5,
                  change=lambda text: text, balance=None):
            """balance — сколько лампортов было у i-го кошелька до минта; без него остатки у всех разные, как у людей."""
            sample = json.dumps(raw_txs[name]["tx"])
            for i in range(people * per_person):
                text = sample.replace(MINTER, address(i // per_person)).replace(ASSET, address(i, kind=9))
                raw = json.loads(change(text))
                before = raw["meta"]["preBalances"][0]
                had(raw, balance(i) if balance else before + 1000 * i)
                self.add(f"m{len(self.rows)}", start - i * every, raw)

        def add(self, signature, ts, raw):
            raw["transaction"]["signatures"][0] = signature
            self.rows.append({"signature": signature, "slot": 1, "blockTime": ts, "err": None})
            self.txs[signature] = raw

        def inspector(self):
            clock, config = FakeClock(), load_config()
            config.mints.window_sec, config.mints.min_minters = 300, 20     # свои пороги: правка config.yaml не роняет
            config.activity.min_txs = 100
            rpc = SolanaRpc(session, [node.url], clock=clock, sleep=clock.sleep)
            return Inspector(rpc, self.registry, self.market, self.files, store, config, self.pad)

    node = await nodes()
    return World(node)


def had(raw, lamports):
    """Остаток плательщика до транзакции; отдал он столько же, сколько в записи."""
    meta = raw["meta"]
    meta["postBalances"][0] += lamports - meta["preBalances"][0]
    meta["preBalances"][0] = lamports


def burst(minted=307, in_window=30):
    return MintBurst(address=STICKVERSE, minted_in_window=in_window, window_start=NOW - 300, ts=NOW,
                     collection=CoreCollection("auth", "STICKVERSE", "https://gateway.irys.xyz/c", minted, minted))


def alert(signal="mint_nft", contract=STICKVERSE):
    return Alert(chain="solana", signal=signal, contract=contract, bucket_start=NOW // 300 * 300, created_at=NOW)


# --- минт NFT --------------------------------------------------------------------------------------------

async def test_crowd_mint_gets_a_full_card(world):
    world.mints(30)
    world.files.found = Metadata(site="https://stickverse.io/mint", image="https://i/c.png")
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert sent.card.title == "STICKVERSE — 307 из 555"
    assert sent.card.numbers == {"Минт": "0.01 SOL", "Floor": "0.15 SOL", "Объём": "12 SOL за 7 дн"}
    assert list(sent.card.buttons) == ["Минт: stickverse.io", "Искать в X", "Tensor", "Коллекция"]
    assert world.market.asked == [STICKVERSE]
    assert sent.card.text()[-1] == "30 шт за 5 мин, 15 из 15 проверенных — разные кошельки"
    assert sent.value == 30


async def test_small_mint_is_counted_exactly(world):
    world.mints(12, per_person=1)
    inspector = world.inspector()
    inspector.config.mints.min_minters = 10
    sent = alert()
    await inspector.nft(sent, burst(in_window=12))
    assert sent.card.text()[-1] == "12 кошельков за 5 мин"


async def test_sample_is_limited(world):
    world.mints(30)
    await world.inspector().nft(alert(), burst())
    assert world.node.count("getTransaction") == 15


async def test_mint_faster_than_a_page_of_signatures_is_not_lost(world):
    """Пока проверка ждала, прошла тысяча транзакций, и все подписи на странице новее повода: чем горячее минт, тем вернее
    он пропадал. Восемьдесят транзакций в секунду и обычное ожидание в 13 секунд — уже этот случай."""
    world.mints(30, start=NOW + 60, every=1)
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert sent.value == 30


async def test_transactions_unknown_to_the_node_are_not_an_empty_sample(world):
    """Узел отстал и на свежие подписи отвечает null: это отказ узла, а не «минтов нет»."""
    world.mints(30)
    world.txs = dict.fromkeys(world.txs)
    with pytest.raises(RpcFailed):
        await world.inspector().nft(alert(), burst())


async def test_wallets_with_the_same_balance_are_a_farm(world):
    """Живой случай 23.12.2026: 100 штук за две секунды, у 39 из 40 прочитанных кошельков ровно 0.0081 SOL."""
    world.mints(30, balance=lambda i: 8_100_000 if i else 9_000_000)
    with pytest.raises(SuppressAlert, match="ферма: у 14 из 15 кошельков перед минтом было ровно 0.0081 SOL"):
        await world.inspector().nft(alert(), burst())


async def test_half_of_equal_balances_is_not_a_farm(world):
    """OnFuzzy начинали и свои, и чужие: среди первых сорока минтов одинаковый остаток был у 9 кошельков из 16."""
    world.mints(30, balance=lambda i: 7_200_000 if i % 6 else 90_000_000 + i)          # в выборке 10 из 15
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert sent.value == 30


async def test_one_wallet_minting_everything_is_not_a_crowd(world):
    world.mints(1, per_person=30)
    with pytest.raises(SuppressAlert, match="1 разный кошелёк на 15 проверенных"):
        await world.inspector().nft(alert(), burst())
    assert world.market.asked == []                         # рынок не спрашивается за тем, что и так не нужно


async def test_old_collection_without_secondary_market_is_dropped(world):
    """Без объёма на вторичке алерт не нужен."""
    world.mints(30)
    world.market.listing = Listing("STICKVERSE", volume_7d=0.0)
    with pytest.raises(SuppressAlert, match="продаж за 7 дней на 0 SOL — меньше 2.5 SOL"):
        await world.inspector().nft(alert(), burst(minted=601))


@pytest.mark.parametrize("volume", [0.0, 0.0099])
async def test_new_collection_has_not_been_traded_yet(world, volume):
    """AIRC Agents, 23.12.2026: первый минт в 16:12:58 UTC, проверка в 16:13:24, и одиннадцать отказов подряд — продаж
    нет. У коллекции, которая минтится первый час, их и быть не может."""
    world.mints(30)
    world.market.listing = Listing("AIRC Agents", volume_7d=volume)
    sent = alert()
    await world.inspector().nft(sent, burst(minted=600))
    assert sent.card.title.startswith("AIRC Agents — 600") and sent.value == 30


@pytest.mark.parametrize("listing", [None, Listing("STICKVERSE")])
async def test_silent_market_does_not_eat_the_alert(world, listing):
    world.mints(30)
    world.market.listing = listing
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert "Объём" not in sent.card.numbers


async def test_refusing_market_does_not_eat_the_alert(world, caplog):
    """Карточка уходит без цифр, а причина видна в логе."""
    world.mints(30)
    world.market.refusal = ClientResponseError(None, (), status=403)
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert sent.card.numbers == {"Минт": "0.01 SOL"} and "Tensor" in sent.card.buttons
    assert "рынок не ответил: ClientResponseError 403" in caplog.text


async def test_mint_through_a_server_has_no_price_and_no_mint_button(world):
    """Phygitals минтит сервер компании: сколько заплатил покупатель, в сети не видно, а минтить там нечего."""
    world.mints(30, name="core_server_mint")
    for i, (signature, raw) in enumerate(world.txs.items()):
        text = json.dumps(raw).replace("62Q9eeDY3eM8A5CnprBGYMPShdBjAzdpBdr71QHsS8dS", address(i)) \
            .replace("phygZDQZJZVHvJGYPGoKPYUtXw7mstSYtTtcuh8LJcC", STICKVERSE)
        world.txs[signature] = json.loads(text)
    world.files.found = Metadata(site="https://phygitals.com")
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert "Минт" not in sent.card.numbers and list(sent.card.buttons)[0] == "Сайт: phygitals.com"


def earlier(world, count, *, hours_back, every=10):
    """Транзакции коллекции до нынешнего окна: читать их не придётся, о темпе говорят сами подписи."""
    start = NOW - 300 - int(hours_back * 3600)
    for i in range(count):
        world.rows.append({"signature": f"old{hours_back}-{i}", "slot": 1, "blockTime": start - i * every, "err": None})


async def test_conveyor_is_dropped_without_reading_transactions(world):
    """Slabz минтит карточки весь день одним темпом. После запуска монитора своей нормы у счётчика ещё нет — её видно
    по подписям коллекции."""
    world.mints(30)
    earlier(world, 95, hours_back=0)
    with pytest.raises(SuppressAlert, match="тем же темпом: 30 за 5 мин, а обычно 30"):
        await world.inspector().nft(alert(), burst(minted=11824))
    assert world.node.count("getTransaction") == 0


async def test_mint_that_woke_up_is_not_a_conveyor(world):
    world.mints(30)
    earlier(world, 10, hours_back=0, every=90)
    sent = alert()
    await world.inspector().nft(sent, burst(minted=11824))
    assert sent.value == 30


async def test_fresh_collection_has_no_usual_pace(world):
    """Минт идёт третий час ровно, но до него коллекции не было: это новость, а не конвейер."""
    world.mints(30)
    earlier(world, 95, hours_back=0)
    sent = alert()
    await world.inspector().nft(sent, burst(minted=125))
    assert sent.value == 30


async def test_endless_flow_of_an_old_collection_is_a_conveyor(world):
    """Тысяча подписей не достаёт даже до начала окна: у коллекции на 65 тысяч штук это обычная жизнь игры."""
    for i in range(1000):
        world.rows.append({"signature": f"s{i}", "slot": 1, "blockTime": NOW - i // 10, "err": None})
    with pytest.raises(SuppressAlert, match="конвейер"):
        await world.inspector().nft(alert(), burst(minted=65163, in_window=234))


SPAM, SPAMMER = "CntJ4dzipTBhpbAHQahcbriGh9b8xffJZJEUPapRf1Nc", "GHDHUm2YiiUoTBxt3P7ZBQaPfogNXAHpUxwoYZSUoscn"
LEAF_OWNER = "9Mt2vXRTRDCvDJMBkuGSUmwMrRAnWE6M7wfekMCUVkba"


async def test_compressed_airdrop_is_spam(world, raw_txs):
    """22.12.2026 один кошелёк за час раздал 103 сжатых NFT со случайным именем на чужие адреса. Стоит это копейки."""
    text = json.dumps(raw_txs["bubblegum_v2_mint"]["tx"]).replace(SPAM, STICKVERSE)
    for i in range(30):
        world.add(f"s{i}", NOW - 5 - i * 9, json.loads(text.replace(LEAF_OWNER, address(i))))
    with pytest.raises(Airdrop, match="раздача: 15 получателей, а платит один кошелёк"):
        await world.inspector().nft(alert(), burst())


async def test_compressed_mint_by_people_themselves_is_a_mint(world, raw_txs):
    text = json.dumps(raw_txs["bubblegum_v2_mint"]["tx"]).replace(SPAM, STICKVERSE)
    for i in range(30):
        own = json.loads(text.replace(LEAF_OWNER, address(i)).replace(SPAMMER, address(i)))
        had(own, 50_000_000 + 1000 * i)
        world.add(f"s{i}", NOW - 5 - i * 9, own)
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert sent.value == 30


async def test_payment_in_tokens_leaves_the_price_out(world):
    def usdc(text):
        raw = json.loads(text)
        payer = raw["transaction"]["message"]["accountKeys"][0]
        rows = lambda amount: [{"accountIndex": 1, "mint": "USDC", "owner": payer, "uiTokenAmount": {"amount": amount}}]
        raw["meta"].update(preTokenBalances=rows("5000000"), postTokenBalances=rows("0"))
        return json.dumps(raw)

    world.mints(30, change=usdc)
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert "Минт" not in sent.card.numbers


async def test_free_mint_is_called_free(world):
    """0.0015 SOL — комиссия самого Metaplex, а не цена."""
    def free(text):
        raw = json.loads(text)
        raw["meta"]["preBalances"][0] -= 8_500_000
        return json.dumps(raw)

    world.mints(30, change=free)
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert sent.card.numbers["Минт"] == "FREE"


async def test_second_sighting_shows_the_growth(world):
    world.mints(30)
    inspector = world.inspector()
    await inspector.nft(alert(), burst(minted=200))
    later = alert()
    later.created_at = NOW + 600
    world.rows = [{**row, "blockTime": row["blockTime"] + 600} for row in world.rows]
    await inspector.nft(later, MintBurst(**{**burst(minted=307).__dict__, "ts": NOW + 600, "window_start": NOW + 300}))
    assert later.card.text()[-1].endswith("· +107 шт за 10 мин")


@pytest.mark.parametrize("dearer, kind", [(0, "минт дешевле вторички"), (90_000_000, "новый минт NFT")])
async def test_mint_is_cheap_by_the_highest_price_paid(world, dearer, kind):
    """Белый список брал по 0.01 SOL, но открыт ли он ещё, неизвестно. Остальные платят по 0.1, и floor 0.15 — не повод."""
    def spend(text):
        raw = json.loads(text)
        raw["meta"]["preBalances"][0] += dearer
        return json.dumps(raw)

    world.mints(15)
    world.mints(15, start=NOW - 155, change=spend)
    world.market.listing = Listing("STICKVERSE", floor=0.15, volume_7d=12, sales_7d=9)
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert sent.card.kind == kind and sent.details == {"owner": "auth"}


async def test_launch_card_takes_the_picture_of_the_page(world):
    world.pad.found = Page("https://launchmynft.io/collections/1/2", None, "https://i/b.png")
    sent = alert("mint_start", "machine")
    await world.inspector().launch(sent, Launch("NFT", STICKVERSE, 1111, (Phase("Public", NOW + 7200, True, None),)))
    assert sent.image_url == "https://i/b.png" and sent.contract_label == "NFT"      # счёта коллекции узел не нашёл
    assert sent.card.text() == ["Для всех 23.12 в 00:53 UTC, через 2 ч"]


async def test_launch_is_called_by_the_name_of_the_collection(world):
    """В автомате записано имя штуки, и у половины проектов это «NFT #»."""
    collection = json.loads((FIXTURES / "core_accounts.json").read_text(encoding="utf-8"))["collection"]
    world.node.methods["getAccountInfo"] = lambda _a, _config: {"value": {"owner": "o", "data": [collection["data"], "base64"]}}
    world.pad.refusal = ClientResponseError(None, (), status=500)       # площадка молчит — карточка всё равно уходит
    world.files.found = Metadata(image="https://i/s.png")
    sent = alert("mint_start", "machine")
    await world.inspector().launch(sent, Launch("NFT", STICKVERSE, 555, (Phase("Public", NOW + 7200, True, "FREE"),)))
    assert sent.card.title == "STICKVERSE — 555 шт" and list(sent.card.buttons) == ["Искать в X", "Коллекция"]
    assert sent.image_url == "https://i/s.png"


@pytest.fixture
def newborn(world):
    """Коллекцию завёл address(0): под созданием — его подпись. У хозяина ещё count коллекций."""
    async def check(sent, *, owner=address(0), count=2):
        world.mints(1)
        world.node.methods["getProgramAccounts"] = lambda _program, _config: [
            {"pubkey": address(i), "account": {"data": ["", "base64"]}} for i in range(count)]
        inspector = world.inspector()
        inspector.settle = 0
        await inspector.newborn(sent, CoreCollection(owner, "STICKVERSE", "https://gateway.irys.xyz/c", 0, 0), "AIRC-20")

    return check


async def test_new_collection_of_a_known_team(world, newborn):
    world.files.found = Metadata(site="https://airc20.com", image="https://i/a.png")
    sent = alert("mint_soon")
    await newborn(sent, count=20)
    assert sent.card.title == "STICKVERSE — новая коллекция" and sent.image_url == "https://i/a.png"
    assert sent.contract_label == "STICKVERSE" and "Сайт: airc20.com" in sent.card.buttons


async def test_team_that_did_not_sign_is_an_impostor(newborn):
    """Хозяином коллекции вписывают любой адрес, его подпись не нужна: карточка повела бы на сайт мошенника."""
    with pytest.raises(SuppressAlert, match="под созданием коллекции нет подписи хозяина"):
        await newborn(alert("mint_soon"), owner=address(1))


@pytest.mark.parametrize("late, sent", [(2, True), (3, False)])
async def test_creation_is_awaited_until_the_node_sees_it(world, newborn, late, sent):
    """Подписка сообщает о коллекции раньше, чем узел отдаёт подпись под её созданием."""
    answers = iter([[]] * late)
    world.node.methods["getSignaturesForAddress"] = lambda _a, _config: next(answers, world.rows)
    told = alert("mint_soon")
    try:
        await newborn(told)
    except SuppressAlert:
        pass
    assert (told.card is not None) == sent


async def test_platform_is_not_a_team(newborn):
    """У 837 из 2 615 коллекций на сотни штук хозяин держит больше двадцати: «хозяин тот же» о них ничего не значит."""
    with pytest.raises(SuppressAlert, match="у хозяина 21 коллекция: это площадка, а не команда"):
        await newborn(alert("mint_soon"), count=21)


@pytest.mark.parametrize("site, button", [("https://", None), ("https://[x", None), ("https://x.com/team", None),
                                          ("https://\u0430irc20.com", "Сайт: xn--irc20-3ve.com")])
async def test_site_of_a_new_collection_is_checked(world, newborn, site, button):
    """Кривую ссылку Discord не примет, и кнопки пропали бы у всех карточек; кириллическая «а» выдала бы себя за сайт."""
    world.files.found = Metadata(site=site)
    sent = alert("mint_soon")
    await newborn(sent)
    assert next((label for label in sent.card.buttons if label.startswith("Сайт")), None) == button


async def test_payment_in_tokens_by_most_leaves_no_price_at_all(world):
    """Троим по списку бесплатно, остальные платят по 20 USDC: «FREE» и «дешевле вторички» были бы неправдой."""
    def usdc(text):
        raw = json.loads(text)
        payer = raw["transaction"]["message"]["accountKeys"][0]
        rows = lambda amount: [{"accountIndex": 1, "mint": "USDC", "owner": payer, "uiTokenAmount": {"amount": amount}}]
        raw["meta"].update(preTokenBalances=rows("20000000"), postTokenBalances=rows("0"))
        return json.dumps(raw)

    world.mints(6)
    world.mints(24, start=NOW - 65, change=usdc)
    world.market.listing = Listing("STICKVERSE", floor=0.15, volume_7d=12, sales_7d=9)
    sent = alert()
    await world.inspector().nft(sent, burst())
    assert "Минт" not in sent.card.numbers and sent.card.kind == "новый минт NFT"


LAUNCHES = json.loads((FIXTURES / "launches.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", ["pad_mint", "pad_mint_other"])
async def test_supply_of_a_launch_site_mint_is_known(world, raw_txs, name):
    """Без выпуска не видно, что всё разобрали. Автомат LaunchMyNFT стоит в её вызове третьим или пятым счётом."""
    known = LAUNCHES[name]
    world.node.methods["getMultipleAccounts"] = lambda addresses, _config: {"value": [
        {"owner": "pad", "data": [known["data"], "base64"]} if one == known["address"] else None for one in addresses]}
    mint = parse_tx(raw_txs[name]["tx"], 1, NOW)
    # Waha, 13.12.2026: автор переименовывал штуки прямо во время минта, а в этом вызове счета стоят иначе
    rename = dataclasses.replace(mint, instructions=(Instruction(PROGRAM, tuple("abcdefg"), ""),))
    assert await world.inspector()._supply([rename, mint]) == supply_in(base64.b64decode(known["data"]))


async def test_two_mints_among_trades_are_not_a_crowd(world):
    """Syndicate Capos 22.12.2026: 12 минтов за час, а среди 15 прочитанных транзакций их два. Двое — не двенадцать."""
    for i in range(60):
        world.mints(1, name="core_guard_mint" if i in (0, 4) else "core_transfer", start=NOW - 5 - i * 4,
                    change=lambda text, who=address(i, kind=3): text.replace(address(0), who))
    with pytest.raises(SuppressAlert, match="в выборке 2 минта"):
        await world.inspector().nft(alert(), burst())


async def test_mints_of_another_collection_do_not_count(world):
    world.mints(30, change=lambda text: text.replace(STICKVERSE, address(1, kind=5)))
    with pytest.raises(SuppressAlert, match="минтов нет"):
        await world.inspector().nft(alert(), burst())


# --- всплеск программы -----------------------------------------------------------------------------------

def program(**changes):
    known = dict(programdata="pd", program=AIRC, deploy_slot=1, deploy_ts=NOW - 5 * 86400, first_ts=NOW - 5 * 86400,
                 name="holdem", instructions=("JoinTable", "Act"), domains=("holdem.gg",))
    return ProgramInfo(**{**known, **changes})


def activity():
    return alert("program_activity", AIRC)


def calls(world, people, count, raw_txs, *, every=5):
    sample = json.dumps(raw_txs["airc_mint"]["tx"])
    payer = raw_txs["airc_mint"]["tx"]["transaction"]["message"]["accountKeys"][0]
    who = random.Random(1)                                  # по кругу нельзя: выборка идёт с шагом и попадала бы в такт
    for i in range(count):
        world.add(f"c{i}", NOW - 1 - i * every, json.loads(sample.replace(payer, address(who.randrange(people)))))


async def test_people_in_a_new_program_make_an_alert(world, raw_txs):
    world.registry.info = program()
    calls(world, 60, 150, raw_txs)
    sent = activity()
    await world.inspector().activity(sent)
    assert sent.value == 150 and sent.card.title == "holdem — 150 транзакций за 15 мин"
    assert sent.card.text()[0].startswith("Программе 5 дн")


@pytest.mark.parametrize("info,reason", [
    (None, "нет в учёте"),
    (program(first_ts=NOW - 40 * 86400), "не новая: первый деплой 40 дн назад"),
    (program(first_ts=0), "не новая"),
    (program(instructions=()), "без имён"),
    (program(calls=frozenset({"pump", "core"})), "торговый маршрут: pump"),
])
async def test_wrong_programs_are_dropped_without_reading_transactions(world, raw_txs, info, reason):
    world.registry.info = info
    calls(world, 60, 150, raw_txs)
    with pytest.raises(SuppressAlert, match=reason):
        await world.inspector().activity(activity())
    assert world.node.count("getTransaction") == 0


async def test_quiet_program_is_dropped(world, raw_txs):
    world.registry.info = program()
    calls(world, 40, 40, raw_txs)
    with pytest.raises(SuppressAlert, match="40 транзакций за 15 мин"):
        await world.inspector().activity(activity())


async def test_single_bot_is_dropped(world, raw_txs):
    world.registry.info = program(name="bot")
    calls(world, 2, 150, raw_txs)
    with pytest.raises(SuppressAlert, match="2 разных кошелька"):
        await world.inspector().activity(activity())


async def test_first_signature_page_full_means_at_least(world, raw_txs):
    world.registry.info = program()
    calls(world, 60, 1000, raw_txs, every=0)
    sent = activity()
    await world.inspector().activity(sent)
    assert "от 1\u00a0000 транзакций" in sent.card.title


# --- давка за газ --------------------------------------------------------------------------------------------

TOPU = "6WTgf5Gt3SHuJeHtxsHuniRMdu2kAAVJLYAcG3nTpxj4"
LAUNCHPAD = "CMZYPASGWeTz7RNGHaRJfCq2XQ5pYK6nDvVQxzkH51zb"
CORE = "CoREENxT6tW1HoK8ypY1SxRMZTcVPm7R94rH4PZNhX7d"


def spike(target=STICKVERSE, kind=NFT, **changes):
    known = dict(name=None, call=None, payers=36, since=NOW, began=NOW, per_block=108_000_000, usual=10_000_000, share=0.7,
                 paid=3_000_000, top=3_000_000, mints=(), tries=())
    return GasSpike(target=target, kind=kind, **{**known, **changes})


@pytest.fixture
def rush(world, raw_txs):
    """Счета по адресам: коллекция — настоящая, STICKVERSE, под своим адресом или под адресом TOPU."""
    accounts = json.loads((FIXTURES / "core_accounts.json").read_text(encoding="utf-8"))
    collection = {"owner": CORE, "space": 200, "data": [accounts["collection"]["data"], "base64"]}
    machine = {"owner": "o", "space": 652, "data": [accounts["candy_machine"]["data"], "base64"]}
    world.known = {STICKVERSE: collection, TOPU: collection}
    world.node.methods.update(
        getAccountInfo=lambda address, _config: {"value": world.known.get(address, machine)},
        getMultipleAccounts=lambda addresses, _config: {"value": [world.known.get(address) for address in addresses]})
    world.tx = lambda name: parse_tx(raw_txs[name]["tx"], 1, NOW)
    return world


def gas_alert(contract=STICKVERSE):
    return alert("gas_spike", contract)


async def test_race_for_a_collection_gets_a_full_card(rush):
    rush.files.found = Metadata(site="https://stickverse.io/mint", image="https://i/c.png")
    minted, sent = rush.tx("core_guard_mint"), gas_alert()
    assert await rush.inspector().gas(sent, spike(mints=(minted,), tries=(minted,))) is None
    assert sent.card.title == "Газ ×12 — минт NFT STICKVERSE"
    assert sent.card.text()[-1] == "Заминчено 307 из 555"
    assert sent.card.numbers == {"Минт": "0.01 SOL", "Floor": "0.15 SOL"}
    assert list(sent.card.buttons) == ["Минт: stickverse.io", "Tensor", "Коллекция"]
    assert rush.market.asked == [STICKVERSE]
    assert (sent.contract_label, sent.image_url, sent.value) == ("STICKVERSE", "https://i/c.png", 11.8)
    assert sent.card.stage == 1                             # впятеро выше порога ×2 — уже новая ступень
    assert sent.tx_hashes == [minted.signature] and sent.window_start == NOW


async def test_failed_attempts_name_the_collection(rush):
    """Retardio Cousins Classic, 30.09.2026: за 20 секунд до первого минта все попытки уже называли свою коллекцию."""
    tries, sent = (rush.tx("core_race_failed"),) * 5, gas_alert(LAUNCHPAD)
    found = await rush.inspector().gas(sent, spike(LAUNCHPAD, CALL, call="MintNftCore", tries=tries))
    assert found == TOPU
    assert sent.card.title == "Газ ×12 — минт NFT STICKVERSE" and "MintNftCore" not in str(sent.card.text())
    assert sent.card.subject == f"{TOPU}@{NOW}" and sent.card.buttons["Коллекция"].endswith(TOPU)
    assert rush.market.asked == [TOPU]                      # адрес коллекции известен и до первого минта


async def test_collection_only_checked_by_the_mint_is_not_its_target(rush, raw_txs):
    """Минт для держателей другой коллекции тоже называет её счёт, но писать в него не может."""
    raw = json.loads(json.dumps(raw_txs["core_race_failed"]["tx"]))
    message = raw["transaction"]["message"]
    gate = message["accountKeys"][-1]                       # последние счета списка — только для чтения
    rush.known = {gate: rush.known[TOPU]}
    tries = (parse_tx(raw, 1, NOW),)
    assert gate not in tries[0].writable
    assert await rush.inspector().gas(gas_alert(LAUNCHPAD), spike(LAUNCHPAD, CALL, call="Mint", tries=tries)) is None


async def test_foreign_account_is_not_taken_for_a_collection(rush):
    """Данные своего счёта автор программы может сделать любыми, а имя из них попало бы в карточку."""
    rush.known = {TOPU: {**rush.known[TOPU], "owner": LAUNCHPAD}}
    tries = (rush.tx("core_race_failed"),)
    assert await rush.inspector().gas(gas_alert(LAUNCHPAD), spike(LAUNCHPAD, CALL, call="Mint", tries=tries)) is None


async def test_attempts_without_a_common_collection_are_told_by_the_program(rush):
    rush.known = {}
    sent = gas_alert(LAUNCHPAD)
    assert await rush.inspector().gas(sent, spike(LAUNCHPAD, CALL, call="MintV2", tries=(rush.tx("core_race_failed"),))) is None
    assert sent.card.title == "Газ ×12 — минт CMZYPA…51zb" and sent.card.text()[-1] == "Вызов: MintV2"


async def test_race_for_an_inscription_shows_its_site(rush):
    rush.registry.info = program()
    sent = gas_alert(AIRC)
    await rush.inspector().gas(sent, spike(AIRC, INSCRIPTION, name="airc-20 airc", tries=(rush.tx("airc_mint"),)))
    assert sent.card.title == "Газ ×12 — минт инскрипций airc-20 airc" and sent.card.stage == 1
    assert "Программа" in sent.card.buttons and sent.contract_label == "airc-20 airc"


async def test_new_collection_without_sales_is_told(rush):
    """Фильтр вторички здесь не нужен: давка идёт в первую минуту минта, продать ещё никто не успел."""
    rush.market.listing = Listing("STICKVERSE", volume_7d=0)
    sent, minted = gas_alert(), rush.tx("core_guard_mint")
    await rush.inspector().gas(sent, spike(mints=(minted,), tries=(minted,)))
    assert sent.card is not None


async def test_broken_node_does_not_eat_the_alert(rush):
    def refuse(*_):
        raise HttpStatus(500)
    rush.node.methods.update(getAccountInfo=refuse, getMultipleAccounts=refuse)
    known, unknown = gas_alert(), gas_alert(LAUNCHPAD)
    await rush.inspector().gas(known, spike(mints=(rush.tx("core_guard_mint"),)))
    await rush.inspector().gas(unknown, spike(LAUNCHPAD, CALL, call="MintV2", tries=(rush.tx("core_race_failed"),)))
    assert known.card.title == "Газ ×12 — минт NFT STICKVERSE"          # имя знает и рынок
    assert unknown.card.title == "Газ ×12 — минт CMZYPA…51zb"


async def test_slow_answers_do_not_hold_the_alert(rush):
    """Минту хватает 45 секунд, чтобы кончиться."""
    async def hang(_):
        await asyncio.sleep(30)
    rush.market.collection = rush.files.read = hang
    inspector, sent = rush.inspector(), gas_alert()
    inspector.patience = 0.05
    async with asyncio.timeout(5):
        await inspector.gas(sent, spike(mints=(rush.tx("core_guard_mint"),)))
    assert sent.card.title == "Газ ×12 — минт NFT STICKVERSE" and "Floor" not in sent.card.numbers

"""Карточки Discord: что увидит человек. Проверяется готовое тело сообщения, а не промежуточные поля."""

from __future__ import annotations

import pytest

from monitor.alerts.format import format_discord
from monitor.mint_link import MintLink
from monitor.models import Alert
from monitor.x_search import X_SEARCH, address_search, collection_search, inscription_search
from solmon.cards import EXPLORER, activity_card, gas_card, launch_card, nft_card, sale_card, soon_card, start_card, wave_card
from solmon.crowd import Crowd
from solmon.detectors.gas import CALL, INSCRIPTION, NFT, GasSpike
from solmon.detectors.sales import Sale
from solmon.detectors.waves import WaveView
from solmon.launchpad import Launch, Page, Phase
from solmon.payments import SOL, USDC, Terms
from solmon.programs import ProgramInfo
from solmon.volt import Listing

AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"
STICKVERSE = "36QPLjo8EtXBcMwhZQ1dz458dTUzvBYHeXQDj7Pr5GNx"
NB = "\u00a0"


def info(**changes):
    known = dict(programdata="pd", program=AIRC, deploy_slot=484232250, deploy_ts=1797862920, first_ts=1797862920,
                 name="airc20", protocol="airc-20", tick="airc", amount="1000", supply=21000,
                 instructions=("Mint", "OpenHolder"), domains=("airc20.com",), calls=frozenset())
    return ProgramInfo(**{**known, **changes})


def wave(**changes):
    known = dict(key="airc-20:airc", protocol="airc-20", tick="airc", program=AIRC, minters=10, mints=21, partial=False,
                 first_ts=1797944575, last_ts=1797946330, amount="1000", supply=None, number=31, previous=0,
                 signatures=("s1", "s2"))
    return WaveView(**{**known, **changes})


def message(card, signal="inscriptions", contract=AIRC):
    return format_discord(Alert(chain="solana", signal=signal, contract=contract, bucket_start=0, card=card), EXPLORER,
                          color=1, network="Solana")


def parts(card, **kwargs):
    sent = message(card, **kwargs)
    embed = sent["embeds"][0]
    buttons = {b["label"]: b["url"] for row in sent.get("components", []) for b in row["components"]}
    return embed["author"]["name"], embed["title"], embed.get("description", "").split("\n"), \
        {f["name"]: f["value"] for f in embed.get("fields", [])}, buttons


def test_launch_card_says_that_the_mint_is_coming():
    kind, title, lines, _, buttons = parts(launch_card(info(), now=1797862920 + 240))
    assert kind == "Скоро минт инскрипций · Solana"
    assert title == "airc-20 airc — программа готова"
    assert lines == ["Задеплоена 4 мин назад, минтов ещё нет", f"За минт 1000 airc · выпуск 21{NB}000"]
    assert list(buttons) == ["Сайт: airc20.com", "Программа"]
    assert buttons["Программа"] == f"https://solscan.io/account/{AIRC}"


def test_launch_card_counts_the_first_mints():
    _, _, lines, _, _ = parts(launch_card(info(), now=1797862920 + 7200, mints=4))
    assert lines[0] == "Задеплоена 2 ч назад, минтов пока 4"


def test_first_mints_counted_by_a_sample_are_marked():
    _, _, lines, _, _ = parts(launch_card(info(), now=1797862920 + 7200, mints=62, exact=False))
    assert lines[0] == "Задеплоена 2 ч назад, минтов пока около 62"


@pytest.mark.parametrize("domains, buttons", [(("airc20.com",), ["Программа"]), ((), ["Программа"]),
                                              (("airc20.com", "fake.io"), ["Сайт: fake.io", "Программа"])])
def test_copy_is_named_so_and_does_not_lead_to_the_site_of_the_original(domains, buttons):
    """Копия AIRC-20 от 22.12.2026 несла в коде адрес оригинала: кнопка повела бы на чужой закрытый минт."""
    copy = info(program="EUNzQYi81sRLRvyiBxaJ6MjLUt4rkHoUnqWeR5XDoLD5", domains=domains)
    card = wave_card(wave(program=copy.program, supply=21000), copy, window_sec=3600, elder=info(), taken=True)
    _, title, lines, _, shown = parts(card)
    assert title == f"airc-20 airc (тикер уже занят) — 31 из 21{NB}000" and list(shown) == [*buttons, "Транзакция"]
    assert lines[-1].startswith("Такой же тикер у программы 2Sm78h…eUcf, она старше")


def test_elder_nobody_used_is_mentioned_and_no_more():
    """Перед запуском AIRC-20 была пробная сборка с тем же сайтом в коде: ссылка ведёт куда надо, пометка лишняя."""
    trial = info(program="6gmTEsmz2wWnDwPx6v9HScxgDWq9cbsfcwxCftYevyNZ", deploy_ts=1797862920 - 29 * 3600)
    for card in (launch_card(info(), now=1797862920 + 240, elder=trial), wave_card(wave(), info(), window_sec=3600, elder=trial)):
        _, title, lines, _, buttons = parts(card)
        assert "тикер" not in title and list(buttons)[0] == "Сайт: airc20.com"
        assert lines[-1].startswith("Такой же тикер у программы 6gmTEs…vyNZ, она старше: задеплоена")


def test_launch_card_of_an_updated_program_without_details():
    """Тикер подставляется при вызове, сайта в коде нет: неизвестное не пишется вовсе."""
    card = launch_card(info(protocol="zkc-20", tick=None, amount=None, supply=None, domains=(), first_ts=1790000000),
                       now=1797862920 + 60)
    _, title, lines, _, buttons = parts(card)
    assert title == "zkc-20 — программа готова"
    assert lines == ["Обновлена 1 мин назад"] and list(buttons) == [X_SEARCH, "Программа"]


def test_first_wave_card_shows_progress():
    kind, title, lines, _, buttons = parts(wave_card(wave(), info(), window_sec=3600))
    assert kind == "Новый минт инскрипций · Solana"
    assert title == f"airc-20 airc — 31 из 21{NB}000"
    assert lines == ["🟩⬜⬜⬜⬜⬜⬜⬜⬜⬜ меньше 1%", "10 кошельков за час · 21 минт · по 1000 airc"]
    assert list(buttons) == ["Сайт: airc20.com", "Программа", "Транзакция"]


def test_memo_wave_points_to_a_mint_not_to_the_memo_program():
    """Мемо-программой пользуется вся сеть: её страница о минте ничего не говорит."""
    memo = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
    card = wave_card(wave(protocol="spl-20", tick="sols", program=memo, number=None), None, window_sec=3600)
    assert card.buttons == {X_SEARCH: inscription_search("spl-20", "sols")} and card.url == "https://solscan.io/tx/s2"
    assert list(parts(card, contract="spl-20:sols")[4]) == [X_SEARCH, "Транзакция"]


def test_grown_wave_card_compares_with_the_previous_one():
    kind, title, lines, _, _ = parts(wave_card(wave(minters=104, mints=2140, partial=True, number=None, previous=50),
                                               info(supply=None), window_sec=3600))
    assert kind == "Минт инскрипций · Solana"
    assert title == "airc-20 airc — от 104 кошельков за час"
    assert lines == [f"Около 2{NB}140 минтов · по 1000 airc · в прошлом сообщении 50 кошельков"]


def test_wave_of_an_unknown_program_leads_to_the_posts_about_it():
    """sais-20, 23.12.2026: в карточке не было ничего о том, где это минтят."""
    _, _, _, _, buttons = parts(wave_card(wave(number=None), None, window_sec=3600))
    assert list(buttons) == [X_SEARCH, "Программа", "Транзакция"]
    assert buttons[X_SEARCH] == inscription_search("airc-20", "airc")


def test_almost_minted_out_wave_is_a_new_stage():
    assert wave_card(wave(number=18_900), info(), window_sec=3600).stage == 1
    assert wave_card(wave(number=5_000), info(), window_sec=3600).stage == 0


def test_strangers_text_cannot_break_the_markup():
    _, title, _, _, _ = parts(wave_card(wave(tick="[x](http://evil)", number=None), None, window_sec=3600))
    assert "](" not in title.replace("\\]", "")


def test_nft_card_with_market_and_supply():
    listing = Listing(name="STICKVERSE", image_url="https://i/1.png", floor=0.15, volume_7d=12.34)
    card = nft_card(address=STICKVERSE, name="STICKVERSE", minted=307, supply=555, minters=24, minted_in_window=31,
                    window_sec=300, price="0.01 SOL", listing=listing, view=None,
                    mint=MintLink("Минт: stickverse.io", "https://stickverse.io/mint"))
    kind, title, lines, numbers, buttons = parts(card, signal="mint_nft", contract=STICKVERSE)
    assert kind == "Минт NFT · Solana"
    assert title == "STICKVERSE — 307 из 555"
    assert lines == ["🟩🟩🟩🟩🟩🟩⬜⬜⬜⬜ 55%", "24 кошелька за 5 мин"]
    assert numbers == {"Минт": "0.01 SOL", "Floor": "0.15 SOL", "Объём": "12.3 SOL за 7 дн"}
    assert list(buttons) == ["Минт: stickverse.io", X_SEARCH, "Tensor", "Коллекция"]
    assert buttons[X_SEARCH] == collection_search("STICKVERSE", STICKVERSE)
    assert buttons["Tensor"] == card.url == f"https://www.tensor.trade/trade/{STICKVERSE}"
    assert buttons["Коллекция"] == f"https://solscan.io/account/{STICKVERSE}"


def test_nft_push_line_carries_price_and_floor():
    listing = Listing(floor=0.15, volume_7d=12.0)
    card = nft_card(address=STICKVERSE, name="STICKVERSE", minted=307, supply=555, minters=24, minted_in_window=31,
                    window_sec=300, price="FREE", listing=listing, mint=None, view=None)
    assert message(card, signal="mint_nft", contract=STICKVERSE)["content"] == \
        "Минт NFT: STICKVERSE — 307 из 555 · минт FREE · floor 0.15 SOL · Solana"


def test_nft_card_of_a_collection_nobody_traded_yet():
    """«Объём 0 SOL за 7 дн» у минта, которому десять минут, — строка ни о чём."""
    listing = Listing(floor=None, volume_7d=0.0)
    card = nft_card(address=STICKVERSE, name="AIRC Agents", minted=307, supply=None, minters=24, minted_in_window=31,
                    window_sec=300, price="FREE", listing=listing, mint=None, view=None)
    assert parts(card, signal="mint_nft", contract=STICKVERSE)[3] == {"Минт": "FREE"}


def agents(*, floor=0.07, sales=5, cost=0.0, minted=1896, supply=2100):
    return nft_card(address=STICKVERSE, name="AIRC Agents", minted=minted, supply=supply, minters=24,
                    minted_in_window=300, window_sec=3600, price="FREE", mint=None, view=None, cost=cost,
                    listing=Listing(floor=floor, volume_7d=0.61, sales_7d=sales))


def test_mint_cheaper_than_the_market_is_news():
    """AIRC Agents, 23.12.2026: в 17:59 UTC третью штуку продали за 0.2 SOL, а две сотни ещё раздавали бесплатно."""
    kind, _, _, numbers, _ = parts(agents(), signal="mint_nft", contract=STICKVERSE)
    assert kind == "Минт дешевле вторички, почти разобрали · Solana"
    assert numbers == {"Минт": "FREE", "Floor": "0.07 SOL", "Объём": "0.61 SOL за 7 дн, 5 продаж"}
    # Вехи порознь: «дешевле вторички» сказано на 40%, потом floor упал — «почти разобрали» всё равно новость
    assert (agents(minted=900).stage, agents(sales=2).stage, agents().stage) == (1, 2, 3)
    assert agents(minted=900).kind == "минт дешевле вторички"


@pytest.mark.parametrize("strange", [
    dict(sales=2), dict(sales=None),            # одну штуку мог продать и сам автор
    dict(floor=0.0199), dict(floor=None),       # бесплатная штука за цент — не повод
    dict(cost=0.05), dict(cost=None),           # комиссии съедят разницу; цена неизвестна
    dict(minted=2100)])                         # минтить уже нечего
def test_cheap_mint_needs_an_open_mint_and_a_real_market(strange):
    assert not agents(**strange).kind.startswith("минт дешевле")


def test_card_of_a_new_collection_by_a_known_team():
    card = soon_card(address=STICKVERSE, name="AIRC Agents", team="airc20",
                     site=MintLink("Сайт: airc20.com", "https://airc20.com"))
    kind, title, lines, _, buttons = parts(card, signal="mint_soon", contract=STICKVERSE)
    assert (kind, title) == ("Скоро минт NFT · Solana", "AIRC Agents — новая коллекция")
    assert lines == ["Хозяин тот же, что у airc20 · минтов ещё нет"]
    assert list(buttons) == ["Сайт: airc20.com", X_SEARCH, "Коллекция"]      # торговать ещё нечем


START = 1799679607                                          # 11.01.2027 15:00:07 UTC
BEAVERS = Launch("THE BEAVERS", STICKVERSE, 1111, (Phase("Public", START, True, "0.1 SOL"),
                                                    Phase("TEAM MINT", START - 90000, False, "FREE")))


def test_start_card_tells_when_how_much_and_where():
    url = "https://launchmynft.io/collections/4jsb/kme7"
    page = Page(url, "https://x.com/th3beaversnft", None)
    kind, title, lines, numbers, buttons = parts(start_card(BEAVERS, page, now=START - 2 * 86400), signal="mint_start",
                                                 contract=STICKVERSE)
    assert (kind, title) == ("Минт NFT 11.01 в 15:00 UTC · Solana", f"THE BEAVERS — 1{NB}111 шт")
    assert lines == ["Для всех 11.01 в 15:00 UTC, через 2 дн", "TEAM MINT 10.01 в 14:00 UTC, FREE"]
    assert numbers == {"Минт": "0.1 SOL"} and buttons["Минт: launchmynft.io"] == url
    assert list(buttons) == ["Минт: launchmynft.io", "X", "Коллекция"]


def test_start_card_of_a_collection_hidden_on_the_site():
    """VIBE и ещё двух будущих стартов из тринадцати на сайте площадки нет, а в сети они есть."""
    kind, _, lines, numbers, buttons = parts(start_card(BEAVERS, None, now=START - 1800), signal="mint_start",
                                             contract=STICKVERSE)
    assert kind == "Минт NFT через 30 мин · Solana"                    # напоминание: в пуше видно, что пора
    assert lines == ["Для всех 11.01 в 15:00 UTC, через 30 мин"]       # фаза команды уже прошла
    assert numbers == {"Минт": "0.1 SOL"} and list(buttons) == [X_SEARCH, "Коллекция"]


def test_start_only_for_a_list_is_called_by_its_name():
    launch = Launch("VIBE", STICKVERSE, 333, (Phase("Listed", START, False, None), Phase("", START + 60, False, None)))
    assert parts(start_card(launch, None, now=START - 60), signal="mint_start", contract=STICKVERSE)[2] == [
        "Listed 11.01 в 15:00 UTC, через 1 мин", "Ещё фаза 11.01 в 15:01 UTC"]


def test_moved_start_says_so():
    kind = parts(start_card(BEAVERS, None, now=START - 86400, moved=True), signal="mint_start", contract=STICKVERSE)[0]
    assert kind == "Минт NFT перенесли на 11.01 в 15:00 UTC · Solana"
    assert start_card(BEAVERS, None, now=START - 600, moved=True).kind == "минт NFT через 10 мин"


def test_strangers_address_does_not_become_a_link():
    """Discord сам делает ссылку из голого адреса, а имена фаз и коллекций пишет кто угодно."""
    launch = Launch("VIBE", STICKVERSE, 333, (Phase("https://evil.xyz/claim", START, False, None),))
    soon = soon_card(address=STICKVERSE, name="VIBE", team="https://evil.xyz/claim", site=None)
    for card in (start_card(launch, None, now=START - 60), soon, wave_card(wave(tick="https://t.co/a", number=None), None,
                                                                            window_sec=3600)):
        assert "://" not in " ".join((card.title, *card.text()))


def test_nft_card_without_market_or_limit():
    card = nft_card(address=STICKVERSE, name="", minted=48, supply=None, minters=21, minted_in_window=25, window_sec=300,
                    price=None, listing=None, mint=None, view=None)
    _, title, _, numbers, buttons = parts(card, signal="mint_nft", contract=STICKVERSE)
    assert title == "36QPLj…5GNx — заминчено 48"
    assert numbers == {} and list(buttons) == [X_SEARCH, "Tensor", "Коллекция"]


def test_almost_minted_out_collection_is_a_new_stage():
    def stage(minted):
        return nft_card(address=STICKVERSE, name="S", minted=minted, supply=555, minters=20, minted_in_window=20,
                        window_sec=300, price=None, listing=None, mint=None, view=None).stage
    assert (stage(300), stage(500), stage(555)) == (0, 2, 2)


def test_sampled_minters_are_told_as_a_sample():
    """Прочитаны 15 минтов из 80: «24 кошелька» было бы выдумкой."""
    card = nft_card(address=STICKVERSE, name="S", minted=300, supply=555, minters=14, checked=15, minted_in_window=80,
                    window_sec=300, price=None, listing=None, mint=None, view=None)
    assert card.lines[-1][0].text == "80 шт за 5 мин, 14 из 15 проверенных — разные кошельки"


def test_hour_reads_as_an_hour():
    card = nft_card(address=STICKVERSE, name="Hashmoles", minted=42, supply=None, minters=20, minted_in_window=42,
                    window_sec=3600, price="FREE", listing=None, mint=None, view=None)
    assert card.lines[-1][0].text == "20 кошельков за час"
    card = nft_card(address=STICKVERSE, name="Hashmoles", minted=42, supply=None, minters=14, checked=15,
                    minted_in_window=42, window_sec=3600, price="FREE", listing=None, mint=None, view=None)
    assert card.lines[-1][0].text == "42 шт за час, 14 из 15 проверенных — разные кошельки"


def test_activity_card():
    crowd = Crowd(txs=15, people=12, payers=12, names={"JoinTable": 9, "ClaimUsdc": 5, "SetConfig": 1, "Act": 1})
    card = activity_card(info(name="holdem", protocol=None, tick=None, domains=("holdem.gg",)), txs=188, capped=False,
                         window_sec=900, crowd=crowd, now=1797862920 + 5 * 86400)
    kind, title, lines, _, buttons = parts(card, signal="program_activity")
    assert kind == "Всплеск новой программы · Solana"
    assert title == "holdem — 188 транзакций за 15 мин"
    assert lines == ["Программе 5 дн · 12 разных кошельков в 15 проверенных транзакциях",
                     "Вызовы: JoinTable, ClaimUsdc, Act"]
    assert list(buttons) == ["Сайт: holdem.gg", "Программа"]


def test_activity_through_a_server_does_not_claim_people():
    """Платит один кошелёк. Счета получателей разные, но сколько за ними людей, в сети не видно."""
    crowd = Crowd(txs=15, people=14, payers=1, relayed=True, names={"Mint": 15})
    card = activity_card(info(protocol=None, tick=None), txs=188, capped=False, window_sec=900, crowd=crowd,
                         now=1797862920 + 86400)
    assert card.text()[0] == "Программе 1 дн · минтит один сервер: 14 разных счетов в 15 проверенных транзакциях"


@pytest.mark.parametrize("txs,stage", [(100, 0), (499, 0), (500, 1), (5000, 2)])
def test_activity_growth_is_a_new_stage(txs, stage):
    crowd = Crowd(txs=15, people=12, payers=12)
    assert activity_card(info(), txs=txs, capped=False, window_sec=900, crowd=crowd, now=1797962920).stage == stage


def test_activity_beyond_one_page_is_at_least():
    crowd = Crowd(txs=15, people=12, payers=12)
    card = activity_card(info(name=None, domains=()), txs=1000, capped=True, window_sec=900, crowd=crowd, now=1797962920)
    assert card.title == f"2Sm78h…eUcf — от 1{NB}000 транзакций за 15 мин"


# --- драка за газ -------------------------------------------------------------------------------------------

TOPU = "6WTgf5Gt3SHuJeHtxsHuniRMdu2kAAVJLYAcG3nTpxj4"


def spike(**changes):
    known = dict(target=TOPU, kind=NFT, name=None, call=None, payers=36, since=1000, began=1000, per_block=108_000_000,
                 usual=10_000_000, share=0.727, paid=3_000_000, top=3_000_000, mints=("tx",), tries=("tx",))
    return GasSpike(**{**known, **changes})


def test_gas_card_tells_how_much_to_pay():
    """TOPU, 18.06.2025, 14:00:00 UTC: первый блок публичного минта."""
    card = gas_card(spike(), now=1000, name="TOPU, Inc.", minted=1214, supply=10_000, price="1.01 SOL",
                    mint=MintLink("Минт: fragmetric.xyz", "https://fragmetric.xyz"),
                    listing=Listing("TOPU, Inc.", floor=1.7, volume_7d=None))
    kind, title, lines, numbers, buttons = parts(card, signal="gas_spike", contract=TOPU)
    assert (kind, title) == ("Solana", "Газ ×12 — минт NFT TOPU, Inc.")       # «Газ» уже в заголовке, как на EVM
    assert lines == ["Priority fee и чаевые минта: 0.11 SOL за блок, вся сеть обычно платит 0.01",
                     "36 кошельков в одном блоке · 73% всех доплат сети", "За транзакцию ставят 0.003 SOL",
                     f"Заминчено 1{NB}214 из 10{NB}000"]
    assert numbers == {"Минт": "1.01 SOL", "Floor": "1.7 SOL"}
    assert list(buttons) == ["Минт: fragmetric.xyz", "Tensor", "Коллекция"]
    assert buttons["Tensor"] == card.url == f"https://www.tensor.trade/trade/{TOPU}"


def test_gas_card_before_the_first_mint():
    """Retardio Cousins Classic, 30.09.2026, 21:00:00 UTC: боты уже ломятся, а минт ещё не открыт."""
    early = spike(payers=21, per_block=16_400_000, share=0.48, paid=100_000, top=1_100_000, mints=())
    _, title, lines, numbers, buttons = parts(gas_card(early, now=1000, name="Retardio Cousins Classic™", minted=0))
    assert title == "Газ ×2.6 — минт NFT Retardio Cousins Classic™"
    assert lines == ["Priority fee и чаевые минта: 0.016 SOL за блок, вся сеть обычно платит 0.01",
                     "21 кошелёк в одном блоке · 48% всех доплат сети",
                     "За транзакцию ставят 0.0001 SOL, каждый десятый — от 0.0011", "Удачных минтов в этих блоках нет"]
    assert numbers == {} and list(buttons) == [X_SEARCH, "Tensor", "Коллекция"]
    assert buttons[X_SEARCH] == collection_search("Retardio Cousins Classic™", early.target)


def test_gas_card_rounds_fees_to_two_digits():
    """SolanaBrokers, 05.09.2026: медиана ставки — 0.000113125 SOL."""
    lines = parts(gas_card(spike(paid=113_125, top=1_000_000, usual=6_784_551), now=1000))[2]
    assert lines[0].endswith("вся сеть обычно платит 0.0068")
    assert lines[2] == "За транзакцию ставят 0.00011 SOL, каждый десятый — от 0.001"


def test_gas_card_when_half_of_the_crowd_pays_nothing_extra():
    lines = parts(gas_card(spike(paid=200, top=1_500_000), now=1000))[2]
    assert lines[2] == "Каждый десятый ставит от 0.0015 SOL за транзакцию"


@pytest.mark.parametrize("since, when", [(990, "за минуту"), (881, "за минуту"), (760, "за 4 мин")])
def test_gas_card_tells_how_long_the_crowd_was_gathering(since, when):
    """Блоки читаются выборочно: за несколько блоков кошельков не меньше, чем насчитано."""
    lines = parts(gas_card(spike(since=since, payers=21, share=0.004), now=1000))[2]
    assert lines[1] == f"От 21 кошелька {when}"


def test_gas_card_of_a_program_names_its_call():
    known = info(name="legends", domains=("legends.fun",), protocol=None, tick=None)
    _, title, lines, _, buttons = parts(gas_card(spike(target=AIRC, kind=CALL, call="MintV2"), now=1000, info=known))
    assert title == "Газ ×12 — минт legends" and lines[-1] == "Вызов: MintV2"
    assert list(buttons) == ["Сайт: legends.fun", "Программа"]


def test_gas_card_of_an_unknown_collection_shows_its_address():
    assert parts(gas_card(spike(), now=1000))[1] == "Газ ×12 — минт NFT 6WTgf5…pxj4"


def test_gas_card_of_an_inscription():
    known = spike(target=AIRC, kind=INSCRIPTION, name="airc-20 airc")
    _, title, _, _, buttons = parts(gas_card(known, now=1000, info=info()))
    assert title == "Газ ×12 — минт инскрипций airc-20 airc"
    assert list(buttons) == ["Сайт: airc20.com", "Программа"]


def test_gas_card_of_a_memo_inscription_has_no_program_page():
    """Тикер в мемо — не адрес: страница обозревателя по нему не откроется."""
    card = gas_card(spike(target="spl-20:sols", kind=INSCRIPTION, name="spl-20 sols"), now=1000)
    _, title, _, _, buttons = parts(card)
    assert title == "Газ ×12 — минт инскрипций spl-20 sols" and buttons == {} and card.url is None


@pytest.mark.parametrize("ratio, stage", [(2, 0), (9.9, 0), (10, 1), (49, 1), (50, 2)])
def test_gas_five_times_hotter_is_a_new_stage(ratio, stage):
    hot = spike(per_block=round((ratio - 1) * 10_000_000))
    assert gas_card(hot, now=1000, base_ratio=2).stage == stage


def test_one_race_is_one_card_and_the_next_phase_is_another():
    first, hotter, later = (gas_card(spike(began=began, share=share), now=1000).subject
                            for began, share in ((1000, 0.1), (1000, 0.9), (4600, 0.1)))
    assert first == hotter != later


def test_gas_push_line():
    sent = message(gas_card(spike(), now=1000, name="TOPU, Inc.", price="1.01 SOL"), signal="gas_spike", contract=TOPU)
    assert sent["content"] == "Газ ×12 — минт NFT TOPU, Inc. · минт 1.01 SOL · Solana"


# --- сбор платежами на один адрес ----------------------------------------------------------------------------

FIGHT, BOME = "3TiAJNCa97K591JfhigpenXKHjBn6pQ3B66Jj4AiwFdj", "6jfC9p4jzTBTGpMrbR8H464kNo1SBGNCW17oDETzSJrf"
X402 = Sale(account="F2dpFyfnK5cyuBtWXeEtVuK69sGv15uJrauSaxiJWA4H", recipient=FIGHT, token=USDC, payments=4)
PRESALE = Sale(account=BOME, recipient=BOME, token=SOL, payments=4)
SOLD = 1762856597                       # 11.11.2025 10:23:17 UTC: продаже FIGHT Pass 21 минута


def sale(which=X402, terms=Terms(50_000_000, multiples=((1, 20),)), **changes):
    known = dict(payments=127, exact=True, people=20, checked=20, window_sec=3600, now=SOLD, began=SOLD - 1260,
                 usual=0.0, balance=6_350_000_000, x402=False)
    return sale_card(which, terms, **{**known, **changes})


def told_of(card):
    return parts(card, signal="identical_deposits", contract=FIGHT)


def test_sale_card_tells_the_price_the_crowd_and_the_site():
    kind, title, lines, _, buttons = told_of(sale(x402=True))
    assert kind == "Одинаковые платежи · Solana"
    assert title == "127 платежей по 50 USDC"
    assert lines == ["На один адрес за 21 мин · 20 из 20 проверенных — разные кошельки", "На адресе сейчас 6.35K USDC",
                     "Комиссию платят не сами кошельки, похоже на x402"]
    assert buttons == {"x402scan": f"https://www.x402scan.com/recipient/{FIGHT}", X_SEARCH: address_search(FIGHT),
                       "Адрес": f"https://solscan.io/account/{FIGHT}"}
    assert sale().url == buttons["Адрес"]               # не счёт токена: по нему не видно, чей он


def test_ordinary_payment_is_not_called_x402():
    _, _, lines, _, buttons = told_of(sale())
    assert not any("x402" in text for text in lines) and list(buttons) == [X_SEARCH, "Адрес"]


def test_presale_card_shows_the_range_and_the_usual_sums():
    terms = Terms(None, common=((500_000_000, 5), (2_000_000_000, 4), (340_000_000, 1), (11_000_000_000, 1)),
                  low=100_000_000, high=11_000_000_000)
    kind, title, lines, _, _ = told_of(sale(PRESALE, terms, balance=312_400_000_000))
    assert kind == "Сбор на один адрес · Solana"
    assert title == "127 платежей по 0.1–11 SOL"
    assert lines[1:] == ["На адресе сейчас 312 SOL", "Чаще всего шлют 0.5, 2 SOL"]


def test_presale_where_every_sum_is_different_lists_none():
    terms = Terms(None, common=((500_000_000, 1), (2_000_000_000, 1)), low=500_000_000, high=2_000_000_000)
    assert not any("Чаще" in text for text in told_of(sale(PRESALE, terms))[2])


def test_several_pieces_at_once():
    _, title, lines, _, _ = told_of(sale(terms=Terms(50_000_000, multiples=((1, 9), (2, 7), (3, 1), (10, 3)))))
    assert title == "127 платежей по 50 USDC ×1–10"
    assert lines[-1] == "Чаще всего ×1 (9), ×2 (7), ×10 (3)"


@pytest.mark.parametrize("began, usual, when", [
    (SOLD - 20, 0.0, "за 1 мин"), (SOLD - 3599, 0.0, "за 59 мин"),
    (SOLD - 3600, 0.0, "за час, началось 1 ч назад"), (SOLD - 90000, 0.0, "за час, началось 1 дн 1 ч назад"),
    (None, 11.6, "за час, обычно 12"), (None, 0.4, "за час"),
])
def test_sale_card_tells_when_it_began(began, usual, when):
    lines = told_of(sale(began=began, usual=usual))[2]
    assert lines[0] == f"На один адрес {when} · 20 из 20 проверенных — разные кошельки"


def test_estimated_count_is_marked_and_unknown_balance_is_left_out():
    """Среди подписей адреса бывает пыль: сколько из них платежей, известно по выборке."""
    for balance in (None, 0):
        _, title, lines, _, _ = told_of(sale(exact=False, balance=balance, checked=14, people=13))
        assert title == "Около 127 платежей по 50 USDC"
        assert lines == ["На один адрес за 21 мин · 13 из 14 проверенных — разные кошельки"]


@pytest.mark.parametrize("n, sales, mints", [(121, "121 платежа", "121 минта"), (122, "122 платежей", "122 минтов"),
                                             (111, "111 платежей", "111 минтов")])
def test_estimates_are_in_the_genitive(n, sales, mints):
    assert sale(payments=n, exact=False).title == f"Около {sales} по 50 USDC"
    lines = parts(wave_card(wave(mints=n, partial=True, number=None), None, window_sec=3600))[2]
    assert lines[0].startswith(f"Около {mints} · ")


@pytest.mark.parametrize("payments, stage", [(100, 0), (499, 0), (500, 1), (2499, 1), (2500, 2)])
def test_five_times_more_payments_is_a_new_message(payments, stage):
    assert sale(payments=payments).stage == stage


def test_sale_push_line():
    assert message(sale(), "identical_deposits", FIGHT)["content"] == \
        "Одинаковые платежи: 127 платежей по 50 USDC · Solana"

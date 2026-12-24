"""Карточки Discord для Solana. Вид и правила — те же, что у EVM-монитора (monitor/alerts/cards.py): что случилось,
сколько, почём и кнопки. Неизвестное не пишется вовсе, числа без экспоненты.

Адреса Solana общий код карточек за адреса не считает (он ждёт 0x…), поэтому кнопки на обозреватель ставятся здесь.
"""

from __future__ import annotations

import time

from monitor.alerts.cards import (ALMOST_OUT_PCT, NAME_MAX, Span, counted, gwei, line, market_buttons, mint_card, number,
                                  percent)
from monitor.alerts.cards import tidy as shared_tidy
from monitor.alerts.format import ExplorerLinks, short_hash
from monitor.detectors.identical_deposits import format_amount
from monitor.market import compact
from monitor.mint_link import MintLink
from monitor.mint_progress import MintProgressView, duration, progress_bar
from monitor.models import Card
from monitor.opensea import CollectionInfo
from monitor.text import plural
from monitor.x_search import X_SEARCH, address_search, collection_search, inscription_search
from solmon.crowd import Crowd
from solmon.detectors.gas import NFT, GasSpike
from solmon.detectors.sales import Sale
from solmon.detectors.waves import WaveView
from solmon.inscribe import MEMO_PROGRAMS
from solmon.launchpad import Launch, Page, Phase
from solmon.payments import DECIMALS, Terms
from solmon.programs import ProgramInfo
from solmon.volt import Listing

EXPLORER = ExplorerLinks(tx="https://solscan.io/tx/{}", address="https://solscan.io/account/{}")
WALLETS = ("кошелёк", "кошелька", "кошельков")
MINTS = ("минт", "минта", "минтов")
PAYMENTS = ("платёж", "платежа", "платежей")
SALES = ("продажа", "продажи", "продаж")
NEW_DAYS = 14
CALLS_SHOWN = 3
STAGE_GROWTH = 5                        # выросло впятеро — это новое сообщение, а не правка
SMALL_BID = 10_000                      # лампортов: ставка мельче двух базовых комиссий ничего не решает
SUMS_SHOWN = 3
PHASES_SHOWN = 4
# Вторичка дороже минта. С сентября 2026 года от трёх продаж до конца минта было у 8 коллекций LaunchMyNFT из 58
RESALE_SALES, RESALE_FLOOR, RESALE_GAIN = 3, 0.02, 2
X402SCAN = "https://www.x402scan.com/recipient/{}"         # сайт продавца по адресу, на который платят
TENSOR = "https://www.tensor.trade/trade/{}"               # страница открывается и по адресу коллекции в сети


def tidy(name: str, limit: int = NAME_MAX) -> str:
    """Имена пишет кто угодно, а Discord сам превращает голый адрес в ссылку: на чужой сайт карточка вести не должна."""
    return shared_tidy(name, limit).replace("://", ":\u200b//")


def _ago(seconds: int) -> str:
    return f"{duration(seconds)} назад" if seconds >= 60 else "только что"


def _token(protocol: str, tick: str | None, *, taken: bool = False) -> str:
    """Копией младшую программу назвать нельзя: вторая AIRC-20, 22.12.2026, была стендом для проверки моста."""
    name = tidy(f"{protocol} {tick}" if tick else protocol, 40)
    return f"{name} (тикер уже занят)" if taken else name


def _program_buttons(info: ProgramInfo | None, program: str, elder: ProgramInfo | None = None,
                     search: str | None = None) -> dict[str, str]:
    """Сайт из байткода пишет автор программы, проверить его некому: домен виден на кнопке. Младшая программа несёт в
    коде и адрес старшей, но с её карточки туда вести нельзя: минт там чужой, и посты о нём тоже. search — поиск в X: он
    встаёт на место неизвестного сайта."""
    known = elder.domains if elder is not None else ()
    site = next((domain for domain in (info.domains if info is not None else ()) if domain not in known), None)
    buttons = {f"Сайт: {site}": f"https://{site}"} if site else {}
    if search and not site and elder is None:
        buttons[X_SEARCH] = search
    return {**buttons, "Программа": EXPLORER.address_url(program)}


def _window(seconds: int) -> str:
    return "час" if seconds == 3600 else duration(seconds)


def _about(n: int, forms: tuple[str, str, str]) -> str:
    """«около 121 минта»: падеж тот же, что после «от»."""
    return counted(n, forms, at_least=True).replace("от", "около", 1)


# --- инскрипции --------------------------------------------------------------------------------------

def _elder_line(elder: ProgramInfo, now: int) -> tuple[Span, ...]:
    """elder — программа с тем же тикером, которую раньше задеплоил другой кошелёк: новая может оказаться подделкой."""
    return line(f"Такой же тикер у программы {short_hash(elder.program)}, она старше: задеплоена "
                f"{_ago(now - elder.deploy_ts)}")


def launch_card(info: ProgramInfo, *, now: int, mints: int = 0, exact: bool = True,
                elder: ProgramInfo | None = None) -> Card:
    """Программа с текстом инскрипции уже в сети, а толпы ещё нет. mints — первые минты, обычно пробы самого автора;
    exact — сосчитаны все, а не по выборке."""
    updated = info.first_ts is not None and info.deploy_ts - info.first_ts > 86400
    so_far = f", минтов пока {'' if exact else 'около '}{number(mints)}" if mints else ", минтов ещё нет"
    lines = [line(f"{'Обновлена' if updated else 'Задеплоена'} {_ago(now - info.deploy_ts)}"
                  + ("" if updated else so_far))]
    facts = []
    if info.amount and info.tick:
        facts.append(f"За минт {tidy(info.amount, 30)} {tidy(info.tick, 24)}")
    if info.supply:
        facts.append(f"выпуск {number(info.supply)}" if facts else f"Выпуск {number(info.supply)}")
    if facts:
        lines.append(line(" · ".join(facts)))
    if elder is not None:
        lines.append(_elder_line(elder, now))
    search = inscription_search(info.protocol or "", info.tick or "")
    return Card(kind="скоро минт инскрипций", title=f"{_token(info.protocol or '', info.tick)} — программа готова",
                url=EXPLORER.address_url(info.program), lines=lines,
                buttons=_program_buttons(info, info.program, search=search))


def wave_card(wave: WaveView, info: ProgramInfo | None, *, window_sec: int, elder: ProgramInfo | None = None,
              taken: bool = False) -> Card:
    """elder — чужая программа с тем же тикером, задеплоенная раньше; taken — ею пользуется толпа, и тикер занят."""
    name = _token(wave.protocol, wave.tick, taken=taken)
    people = counted(wave.minters, WALLETS, at_least=wave.partial)
    supply = info.supply if info is not None else None
    lines, stage = [], 0
    if wave.number is not None and supply:
        title = f"{name} — {number(wave.number)} из {number(supply)}"
        lines.append(line(f"{progress_bar(wave.number, supply)} {percent(wave.number, supply)}"))
        facts = [f"{people} за {_window(window_sec)}"]
        stage = int(100 * wave.number / supply >= ALMOST_OUT_PCT)
    else:
        title, facts = f"{name} — {people} за {_window(window_sec)}", []
    facts.append(_about(wave.mints, MINTS) if wave.partial else counted(wave.mints, MINTS))
    if wave.amount:
        facts.append(f"по {tidy(wave.amount, 30)} {tidy(wave.tick, 24)}")
    if wave.previous:
        facts.append(f"в прошлом сообщении {counted(wave.previous, WALLETS)}")
    told = " · ".join(facts)
    lines.append(line(told[:1].upper() + told[1:]))
    if elder is not None:
        lines.append(_elder_line(elder, wave.last_ts))
    last = wave.signatures[-1] if wave.signatures else None
    memo = wave.program in MEMO_PROGRAMS                    # её страница — это мемо всей сети, а не этот минт
    search = inscription_search(wave.protocol, wave.tick)
    return Card(kind="минт инскрипций" if wave.previous else "новый минт инскрипций", title=title,
                url=EXPLORER.tx_url(last) if memo and last else EXPLORER.address_url(wave.program), lines=lines,
                buttons={X_SEARCH: search} if memo
                else _program_buttons(info, wave.program, elder if taken else None, search),
                tx=last, stage=stage)


# --- NFT ---------------------------------------------------------------------------------------------

def nft_card(*, address: str, name: str, minted: int, supply: int | None, minters: int, minted_in_window: int,
             window_sec: int, price: str | None, listing: Listing | None, mint: MintLink | None,
             view: MintProgressView | None, checked: int | None = None, cost: float | None = None) -> Card:
    """view — прошлая засечка этой коллекции; checked — сколько минтов прочитано, если не все; cost — почём минтят сейчас,
    в SOL, 0 — бесплатно."""
    market = CollectionInfo(slug="", floor_price=listing.floor, floor_symbol="SOL") if listing is not None else None
    seen = MintProgressView(previous=view.previous if view else None, now=view.now if view else 0, supply=minted,
                            max_supply=supply)
    card = mint_card(name=name or short_hash(address), address=address, minters=minters, window_sec=window_sec,
                     price=price, info=market, view=seen, mint=mint)
    if view is None:
        card.kind = card.kind.removeprefix("новый ")        # засечек не ведём — «новый» было бы выдумкой
    whole = f"{counted(minters, WALLETS)} за {duration(window_sec)}"
    if checked is None:
        told = f"{counted(minters, WALLETS)} за {_window(window_sec)}"
    else:
        told = (f"{number(minted_in_window)} шт за {_window(window_sec)}, {number(minters)} из {number(checked)} "
                "проверенных — разные кошельки")
    card.lines[-1] = line(card.lines[-1][0].text.replace(whole, told, 1))
    if listing is not None and listing.volume_7d:
        card.numbers["Объём"] = f"{compact(listing.volume_7d)} SOL за 7 дн" + (
            f", {counted(listing.sales_7d, SALES)}" if listing.sales_7d else "")
    cheap = _cheaper_than_market(listing, cost) and (supply is None or minted < supply)
    if cheap:
        card.kind = "минт дешевле вторички" + (", почти разобрали" if card.stage else "")
    card.stage = 2 * card.stage + cheap                     # вехи порознь: одна не должна скрыть другую
    card.url = card.buttons["Tensor"] = TENSOR.format(address)
    card.buttons["Коллекция"] = EXPLORER.address_url(address)
    return card


def _cheaper_than_market(listing: Listing | None, cost: float | None) -> bool:
    """Продажам есть кому верить, и разницу не съедят комиссии."""
    if listing is None or cost is None or listing.floor is None:
        return False
    return (listing.sales_7d or 0) >= RESALE_SALES and listing.floor >= max(RESALE_FLOOR, RESALE_GAIN * cost)


def soon_card(*, address: str, name: str, team: str, site: MintLink | None) -> Card:
    """Коллекцию завёл хозяин, чей прошлый минт собирал толпу."""
    buttons = {site.label: site.url} if site is not None else {}
    return Card(kind="скоро минт NFT", title=f"{tidy(name, 60) or short_hash(address)} — новая коллекция",
                url=EXPLORER.address_url(address),
                lines=[line(f"Хозяин тот же, что у {tidy(team, 40)} · минтов ещё нет")],
                buttons={**buttons, X_SEARCH: collection_search(name, address),
                         "Коллекция": EXPLORER.address_url(address)})


def start_card(launch: Launch, page: Page | None, *, now: int, moved: bool = False) -> Card:
    """Минт ещё не начался, а дата, цена и выпуск уже в сети. page — страница минта, если площадка её показывает; moved — в
    прошлом сообщении стояло другое время."""
    opens, address = launch.opens, launch.collection
    left = f"через {duration(opens.start - now)}"
    others = sorted((phase for phase in launch.phases if phase is not opens and phase.start > now),
                    key=lambda phase: phase.start)
    lines = [line(f"{'Для всех' if opens.public else _phase(opens)} {_moment(opens.start)}, {left}")]
    lines += [line(f"{_phase(phase)} {_moment(phase.start)}" + (f", {phase.price}" if phase.price else ""))
              for phase in others[:PHASES_SHOWN]]
    mint = MintLink("Минт: launchmynft.io", page.url) if page is not None else None
    buttons = market_buttons(CollectionInfo(slug="", twitter_url=page.twitter_url) if page is not None else None, mint,
                             collection_search(launch.name, address))
    when = left if opens.start - now <= 3600 else f"{'перенесли на ' if moved else ''}{_moment(opens.start)}"
    return Card(kind=f"минт NFT {when}",                    # время нужно уже в пуше
                title=f"{tidy(launch.name, 60) or short_hash(address)} — {number(launch.supply)} шт",
                url=page.url if page is not None else EXPLORER.address_url(address), lines=lines,
                numbers={"Минт": opens.price} if opens.price else {},
                buttons={**buttons, "Коллекция": EXPLORER.address_url(address)})


def _phase(phase: Phase) -> str:
    return tidy(phase.name, 40) or "Ещё фаза"


def _moment(ts: int) -> str:
    return time.strftime("%d.%m в %H:%M UTC", time.gmtime(ts))


# --- давка за газ ------------------------------------------------------------------------------------

def _fee(lamports: int) -> str:
    """Две значащие цифры, как у газа на EVM: 0.028, 0.00011."""
    return gwei(lamports / 1e9)


def _bids(spike: GasSpike) -> str:
    """Сколько ставить, чтобы успеть: половина кошельков и самые быстрые."""
    paid, top = _fee(spike.paid), _fee(spike.top)
    if spike.paid < SMALL_BID <= spike.top:
        return f"Каждый десятый ставит от {top} SOL за транзакцию"
    return f"За транзакцию ставят {paid} SOL" + (f", каждый десятый — от {top}" if top != paid else "")


def gas_card(spike: GasSpike, *, now: int, name: str | None = None, minted: int | None = None,
             supply: int | None = None, price: str | None = None, listing: Listing | None = None,
             mint: MintLink | None = None, info: ProgramInfo | None = None, base_ratio: float = 2) -> Card:
    """minted, supply, listing и mint бывают только у коллекций, info — у программ. Чего узнать не удалось, того в
    карточке нет: давка длится минуту, и ждать ответов некогда."""
    subject = spike.name or name or (info.name if info is not None else None) or short_hash(spike.target)
    size = number(round(spike.ratio)) if spike.ratio >= 10 else f"{spike.ratio:.1f}".removesuffix(".0")
    minutes = (now - spike.since) // 60
    crowd = [f"{counted(spike.payers, WALLETS, at_least=now > spike.since)} "
             + ("в одном блоке" if now <= spike.since else f"за {minutes} мин" if minutes > 1 else "за минуту")]
    if spike.share >= 0.01:
        crowd.append(f"{round(100 * spike.share)}% всех доплат сети")
    text = " · ".join(crowd)
    lines = [line(f"Priority fee и чаевые минта: {_fee(spike.per_block)} SOL за блок, вся сеть обычно платит "
                  f"{_fee(spike.usual)}"),
             line(text[:1].upper() + text[1:]), line(_bids(spike))]
    if minted:
        lines.append(line(f"Заминчено {number(minted)}" + (f" из {number(supply)}" if supply else "")))
    elif not spike.mints:
        lines.append(line("Удачных минтов в этих блоках нет"))
    if spike.call:
        lines.append(line(f"Вызов: {tidy(spike.call, 40)}"))
    page = None if ":" in spike.target else EXPLORER.address_url(spike.target)      # тикер из мемо — не адрес
    numbers = {"Минт": price} if price else {}
    buttons = {mint.label: mint.url} if mint is not None else {}
    if listing is not None and listing.floor is not None:
        numbers["Floor"] = f"{compact(listing.floor)} SOL"
    if spike.kind == NFT:
        if mint is None:
            buttons[X_SEARCH] = collection_search(name, spike.target)
        buttons["Tensor"] = TENSOR.format(spike.target)
        buttons["Коллекция"] = page
    elif page is not None:
        buttons.update(_program_buttons(info, spike.target))
    stage, level = 0, base_ratio * STAGE_GROWTH
    while spike.ratio >= level:
        stage, level = stage + 1, level * STAGE_GROWTH
    return Card(kind="газ", title=f"Газ ×{size} — {spike.kind} {tidy(subject, 60)}",
                url=buttons.get("Tensor", page), lines=lines, numbers=numbers, buttons=buttons,
                subject=f"{spike.target}@{spike.began}", stage=stage)      # следующая фаза минта — новая карточка


# --- сбор платежами на один адрес --------------------------------------------------------------------

def _when(now: int, window_sec: int, began: int | None, usual: float) -> str:
    if began is not None and now - began < window_sec:
        return f"за {duration(max(60, now - began))}"
    told = f"за {_window(window_sec)}"
    if began is not None:
        return f"{told}, началось {_ago(now - began)}"
    return f"{told}, обычно {number(round(usual))}" if usual >= 1 else told


def sale_card(sale: Sale, terms: Terms, *, payments: int, exact: bool, people: int, checked: int, window_sec: int,
              now: int, began: int | None, usual: float, balance: int | None, x402: bool,
              base: int = 100) -> Card:
    """Что продают, в сети не видно: известны адрес, цена и толпа. Сайт продавца x402 показывает x402scan."""
    def money(amount: int) -> str:
        return format_amount(amount, DECIMALS[sale.token])

    price = money(terms.unit) if terms.unit is not None else f"{money(terms.low)}–{money(terms.high)}"
    count = counted(payments, PAYMENTS) if exact else _about(payments, PAYMENTS).capitalize()
    title = f"{count} по {price} {sale.token}"
    lines = [line(f"На один адрес {_when(now, window_sec, began, usual)} · {number(people)} из {number(checked)} "
                  "проверенных — разные кошельки")]
    if balance:
        lines.append(line(f"На адресе сейчас {compact(balance / 10 ** DECIMALS[sale.token])} {sale.token}"))
    if len(terms.multiples) > 1:
        title += f" ×1–{max(pieces for pieces, _ in terms.multiples)}"
        often = sorted(terms.multiples, key=lambda known: (-known[1], known[0]))[:SUMS_SHOWN]
        lines.append(line("Чаще всего " + ", ".join(f"×{pieces} ({number(times)})" for pieces, times in often)))
    elif terms.unit is None:
        often = [money(amount) for amount, times in terms.common[:SUMS_SHOWN] if times > 1]
        if often:
            lines.append(line(f"Чаще всего шлют {', '.join(often)} {sale.token}"))
    # Адрес публикуют в самом посте о сборе: по нему и находится, что продают
    buttons = {X_SEARCH: address_search(sale.recipient), "Адрес": EXPLORER.address_url(sale.recipient)}
    if x402:
        lines.append(line("Комиссию платят не сами кошельки, похоже на x402"))
        buttons = {"x402scan": X402SCAN.format(sale.recipient), **buttons}
    stage, level = 0, base * STAGE_GROWTH
    while payments >= level:
        stage, level = stage + 1, level * STAGE_GROWTH
    return Card(kind="одинаковые платежи" if terms.unit is not None else "сбор на один адрес", title=title,
                url=EXPLORER.address_url(sale.recipient), lines=lines, buttons=buttons, stage=stage)


# --- всплеск программы -------------------------------------------------------------------------------

def activity_card(info: ProgramInfo, *, txs: int, capped: bool, window_sec: int, crowd: Crowd, now: int,
                  base_txs: int = 100) -> Card:
    name = tidy(info.name, 40) if info.name else short_hash(info.program)
    count = counted(txs, ("транзакция", "транзакции", "транзакций"), at_least=capped)
    age = now - (info.first_ts if info.first_ts is not None else info.deploy_ts)
    # Минтит сервер: счета получателей разные, но сколько за ними людей, в сети не видно.
    forms = ("разный счёт", "разных счёта", "разных счетов") if crowd.relayed else \
        ("разный кошелёк", "разных кошелька", "разных кошельков")
    people = f"{'минтит один сервер: ' if crowd.relayed else ''}{number(crowd.people)} {plural(crowd.people, *forms)}"
    checked = f"{number(crowd.txs)} проверенных {plural(crowd.txs, 'транзакции', 'транзакциях', 'транзакциях')}"
    lines = [line(f"Программе {duration(age)} · {people} в {checked}")]
    if crowd.names:
        shown = [name for name, _ in sorted(crowd.names.items(), key=lambda kv: (-kv[1], kv[0]))[:CALLS_SHOWN]]
        lines.append(line("Вызовы: " + ", ".join(tidy(name, 40) for name in shown)))
    stage, level = 0, base_txs * STAGE_GROWTH
    while txs >= level:
        stage, level = stage + 1, level * STAGE_GROWTH
    return Card(kind="всплеск новой программы", title=f"{name} — {count} за {duration(window_sec)}",
                url=EXPLORER.address_url(info.program), lines=lines, buttons=_program_buttons(info, info.program),
                stage=stage)

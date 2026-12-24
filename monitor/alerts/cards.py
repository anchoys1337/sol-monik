"""Карточки Discord: у каждого сигнала — свой короткий вид.

Функции здесь — только текст: готовые числа на входе, Card на выходе, без запросов и без разметки канала. Неизвестное
не пишется вовсе.
"""

from __future__ import annotations

from decimal import Decimal
from typing import TYPE_CHECKING

from monitor.market import coin, compact
from monitor.mint_progress import duration, progress_bar
from monitor.models import Card, Span
from monitor.text import plural
from monitor.x_search import X_SEARCH, collection_search

if TYPE_CHECKING:
    from monitor.mint_link import MintLink
    from monitor.mint_progress import MintProgressView
    from monitor.opensea import CollectionInfo

NBSP = "\u00a0"
NAME_MAX = 80                   # длинное имя коллекции не должно вытеснить цифру из заголовка
SILENCE_SEC = 3600              # минт, молчавший дольше, вернулся: об этом говорит первая строка карточки
ALMOST_OUT_PCT = 90.0

WALLETS = ("кошелёк", "кошелька", "кошельков")


# --- мелочи ----------------------------------------------------------------------------------------

def number(n: int) -> str:
    """1000 → «1 000»; пробел неразрывный, чтобы число не переносилось посередине."""
    return f"{n:,}".replace(",", NBSP)


def tidy(name: str, limit: int = NAME_MAX) -> str:
    """Имя из контракта или OpenSea одной строкой и не длиннее limit."""
    name = " ".join(name.split())
    return name if len(name) <= limit else name[:limit - 1].rstrip() + "…"


def counted(n: int, forms: tuple[str, str, str], *, at_least: bool = False, at_most: bool = False) -> str:
    """«21 кошелёк», «36 кошельков»; at_least — «от 21 кошелька»: посчитана только часть; at_most — «до 21 кошелька»:
    кто-то посчитан дважды."""
    if at_least or at_most:
        return f"{'от' if at_least else 'до'} {number(n)} {forms[1] if plural(n, *forms) == forms[0] else forms[2]}"
    return f"{number(n)} {plural(n, *forms)}"


def percent(supply: int | Decimal, limit: int | Decimal) -> str:
    """Доля минта. К краям не округляется: 9 996 из 10 000 — это ещё не 100%, а 5 — уже не ноль."""
    if supply >= limit:
        return "100%"
    share = 100 * supply / limit
    if 0 < share < 1:
        return "меньше 1%"
    return f"{min(99, round(share))}%"


def gwei(value: float) -> str:
    """Газ двумя значащими цифрами и без экспоненты: 0.35, 0.084, 2.5, 12."""
    if value >= 10:
        return number(round(value))
    return format(Decimal(f"{value:.2g}").normalize(), "f")


def line(*parts: str | Span) -> tuple[Span, ...]:
    return tuple(part if isinstance(part, Span) else Span(part) for part in parts)


def volume_number(info: CollectionInfo) -> str | None:
    """Объём OpenSea. У молодой коллекции сутки и есть всё время — одно число вместо двух одинаковых."""
    day, total, symbol = info.volume_24h, info.volume_total, info.volume_symbol or "ETH"
    if day is None and total is None:
        return None
    if day is None:
        return f"{compact(total)} {symbol}"
    if total is None:
        return f"{compact(day)} {symbol} за 24 ч"
    if compact(day) == compact(total):
        return f"{compact(total)} {symbol}"
    return f"{compact(day)} {symbol} за 24 ч\n{compact(total)} всего"


def market_numbers(price: str | None, info: CollectionInfo | None) -> dict[str, str]:
    """Минт против floor — первое, что сравнивают; объём отвечает, есть ли кому продать."""
    numbers: dict[str, str] = {}
    if price:
        numbers["Минт"] = price
    if info is not None:
        if info.floor_price is not None:
            numbers["Floor"] = f"{coin(info.floor_price)} {info.floor_symbol or 'ETH'}"
        volume = volume_number(info)
        if volume:
            numbers["Объём"] = volume
    return numbers


def market_buttons(info: CollectionInfo | None, mint: MintLink | None = None,
                   search: str | None = None) -> dict[str, str]:
    """Минт — первой кнопкой. Если он на OpenSea, вторая кнопка туда же не нужна: вторичка — соседняя вкладка, и на неё
    ведёт заголовок карточки. search — ссылка на поиск в X: она встаёт на место неизвестного аккаунта."""
    buttons = {mint.label: mint.url} if mint is not None else {}
    if info is not None and info.opensea_url and not (mint is not None and mint.on_opensea):
        buttons["OpenSea"] = info.opensea_url
    if info is not None and info.twitter_url:
        buttons["X"] = info.twitter_url
    elif search:
        buttons[X_SEARCH] = search
    return buttons


# --- минт ------------------------------------------------------------------------------------------

def mint_card(*, name: str, address: str, minters: int, window_sec: int, price: str | None,
              info: CollectionInfo | None, view: MintProgressView | None, almost_pct: float = ALMOST_OUT_PCT,
              mint: MintLink | None = None, at_most: bool = False) -> Card:
    supply = view.supply if view is not None else None
    limit = view.max_supply if view is not None else None
    previous = view.previous if view is not None else None
    title, lines, stage, kind = tidy(name), [], 0, "минт NFT"
    if supply is not None and limit:
        title += f" — {number(supply)} из {number(limit)}"
        lines.append(line(f"{progress_bar(supply, limit)} {percent(supply, limit)}"))
        stage = int(100 * supply / limit >= almost_pct)
    elif supply is not None:
        title += f" — заминчено {number(supply)}"

    if stage:
        kind += ", разобрали" if supply >= limit else ", почти разобрали"
    elif view is not None and previous is None:
        kind = "новый минт NFT"
    elif previous is not None and view.now - previous.last_ts >= SILENCE_SEC:
        kind += f", снова после {duration(view.now - previous.last_ts)} тишины"

    facts = f"{counted(minters, WALLETS, at_most=at_most)} за {duration(window_sec)}"
    if previous is not None and supply is not None and previous.first_supply is not None \
            and supply > previous.first_supply:
        facts += f" · +{number(supply - previous.first_supply)} шт за {duration(view.now - previous.first_ts)}"
    lines.append(line(facts))
    return Card(kind=kind, title=title, url=info.opensea_url if info is not None else None, lines=lines,
                numbers=market_numbers(price, info),
                buttons=market_buttons(info, mint, collection_search(name, address)), stage=stage)


# --- смарт-мани ------------------------------------------------------------------------------------


# --- газ -------------------------------------------------------------------------------------------


# --- одинаковые платежи ----------------------------------------------------------------------------


# --- редкие сигналы --------------------------------------------------------------------------------




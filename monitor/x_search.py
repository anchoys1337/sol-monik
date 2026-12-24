"""Ссылка «Искать в X» там, где сайт или аккаунт проекта неизвестен."""

from __future__ import annotations

import re
from urllib.parse import quote

from monitor.alerts.format import DISCORD_BUTTON_URL_MAX, short_hash

X_SEARCH = "Искать в X"
_CASHTAG = re.compile(r"[a-z][a-z0-9]*", re.ASCII | re.IGNORECASE)


def _url(query: str) -> str:
    return f"https://x.com/search?q={quote(query, safe='')}&f=live"


def _phrase(text: str) -> str:
    """Имя и тикер пишет автор проекта: своя кавычка внутри закрыла бы фразу, а дальше пошли бы его операторы."""
    return " ".join(text.replace('"', " ").split())


def address_search(address: str) -> str:
    return _url(address)


def collection_search(name: str | None, address: str) -> str:
    """По имени и по адресу контракта. Имя вроде Junk — просто слово, поэтому рядом с ним ищется mint или nft. Приписку
    в скобках — «Cubist Hoods (Genesis BMT Collection)» — в постах не повторяют."""
    phrase = _phrase((name or "").partition(" (")[0])
    if not phrase or phrase == short_hash(address):
        return address_search(address)
    url = _url(f'("{phrase}" (mint OR nft)) OR {address}')
    return url if len(url) <= DISCORD_BUTTON_URL_MAX else address_search(address)


def inscription_search(protocol: str, tick: str) -> str:
    """По кэштегу и по тикеру рядом с протоколом: ink-20 пишут и слитно."""
    where = f'("{protocol}" OR {protocol.replace("-", "")})' if "-" in protocol else f'"{protocol}"'
    tick = _phrase(tick.replace("$", " "))
    if not tick or tick.startswith("0x"):       # тикер из эмодзи: вместо него hex, а его никто не пишет
        return _url(where)
    query = f'"{tick}" {where}'
    return _url(f"${tick} OR ({query})" if _CASHTAG.fullmatch(tick) else query)

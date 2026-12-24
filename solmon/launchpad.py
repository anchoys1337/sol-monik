"""LaunchMyNFT: старты, назначенные заранее. Дата, цена и выпуск лежат в счёте автомата в сети, иногда за недели до минта.

Программа закрытая, раскладка снята со всех её счетов 24.12.2026. Незнакомый счёт пропускается целиком: дата из чужих
байтов хуже молчания. На сайте площадки нужен только адрес страницы минта, в сети его нет.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass

import aiohttp

from monitor.detectors.identical_deposits import format_amount
from solmon.base58 import b58encode
from solmon.core_nft import read_text
from solmon.metadata import web_url
from solmon.parse import Tx
from solmon.payments import DECIMALS, SOL, STABLES

PROGRAM = "F9SixdqdmEBP5kprp2gZPZNeMmfHJRCTMFjN22dx3akf"
MACHINE = bytes.fromhex("6c2cf9be15121b7f")     # первые байты счёта автомата
SITE = "https://launchmynft.io/"
NAME = 82                               # перед именем — слот создания, хозяин и служебные поля
SETTINGS = range(60, 200)               # между коллекцией и фазами: у счетов в сети от 64 до 148 байт
PHASES_MAX = 40
SANE_START = range(1_400_000_000, 7_000_000_000)        # вместо даты бывает число 200 или заглушка на века вперёд
FOR_ALL, FOR_KEYS = 2, 4                # кого пускает фаза
ADMISSION = {0: 36, 1: 33}              # остальных: лимит и корень списка или токен, который надо держать
_NUMBER = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


@dataclass(frozen=True)
class Phase:
    name: str                           # пусто — вместо имени площадка записала номер
    start: int
    public: bool                        # пускают всех, а не по списку или токену
    price: str | None                   # None — монета незнакомая


@dataclass(frozen=True)
class Launch:
    name: str
    collection: str
    supply: int
    phases: tuple[Phase, ...]

    @property
    def opens(self) -> Phase:
        """Первая фаза для всех; если таких нет — просто первая."""
        return min([phase for phase in self.phases if phase.public] or self.phases, key=lambda phase: phase.start)


@dataclass(frozen=True)
class Page:
    url: str
    twitter_url: str | None
    image: str | None


def machines_in(tx: Tx) -> tuple[str, ...]:
    """Счета, один из которых автомат: в 772 минтах из 772 он стоял в вызове площадки третьим или пятым."""
    call = next((ins.accounts for ins in tx.instructions if ins.program == PROGRAM), ())
    return tuple(call[at] for at in (2, 4) if at < len(call))


def supply_in(data: bytes) -> int | None:
    """Выпуск из счёта автомата. None — это не автомат, или выдано больше, чем в нём записано."""
    head = _head(data) if data.startswith(MACHINE) else None
    return head[1] if head is not None and head[1] >= head[2] else None


def parse_launch(data: bytes) -> Launch | None:
    """None — всё роздано, фаз с датой нет или счёт не читается."""
    head = _head(data)
    if head is None or head[2] >= head[1]:
        return None
    name, supply, _, at = head
    phases = next(filter(None, (_phases(data, at + 41 + size) for size in SETTINGS)), None)
    if phases is None:
        return None
    return Launch(name.rstrip(" #"), b58encode(data[at + 9:at + 41]), supply, phases)       # записано имя штуки без номера


def _head(data: bytes) -> tuple[str, int, int, int] | None:
    """Имя, выпуск, сколько выдано и где эти числа лежат."""
    try:
        name, at = read_text(data, NAME)
        _, at = read_text(data, read_text(data, at)[1])
        creators, = struct.unpack_from("<I", data, at)
        at += 6 + 33 * creators                             # с долями и роялти
        return name, *struct.unpack_from("<II", data, at), at
    except (struct.error, ValueError):
        return None


def _phases(data: bytes, at: int) -> tuple[Phase, ...] | None:
    try:
        count, = struct.unpack_from("<I", data, at)
        if not 1 <= count <= PHASES_MAX:
            return None
        found, at = [], at + 4
        for _ in range(count):
            phase, at = _phase(data, at)
            found.append(phase)
        return tuple(found)
    except (struct.error, ValueError, LookupError):
        return None


def _phase(data: bytes, at: int) -> tuple[Phase, int]:
    start, amount = struct.unpack_from("<qQ", data, at)
    if start not in SANE_START:
        raise ValueError("не дата")
    coin, at = _option(data, at + 16, 32)
    admits, at = data[at], at + 1
    if admits == FOR_ALL:
        _, at = _option(data, at, 4)                        # сколько в одни руки
    elif admits == FOR_KEYS:
        at += 8 + 32 * struct.unpack_from("<I", data, at)[0]
    else:
        at += ADMISSION[admits]
    _, at = _option(data, at, 8)                            # конец фазы
    _, at = _option(data, at, 4)                            # её выпуск, за ним — сколько выдано
    token, at = _option(data, at + 4, 32)
    name, at = read_text(data, at)
    return Phase("" if _NUMBER.fullmatch(name) else name, start, admits == FOR_ALL and token is None,
                 _price(amount, coin)), at + 10


def _option(data: bytes, at: int, size: int) -> tuple[bytes | None, int]:
    if data[at] > 1:
        raise ValueError("не признак")
    end = at + 1 + size * data[at]
    return data[at + 1:end] or None, end


def _price(amount: int, coin: bytes | None) -> str | None:
    if not amount:
        return "FREE"
    token = STABLES.get(b58encode(coin)) if coin else SOL
    return f"{format_amount(amount, DECIMALS[token])} {token}" if token else None


class LaunchMyNft:
    """Открытый API для программ: https://launchmynft.io/llms.txt."""

    def __init__(self, session: aiohttp.ClientSession, *, base_url: str = f"{SITE}v1/collections",
                 timeout_sec: float = 15):
        self._session, self._base = session, base_url
        self._timeout = aiohttp.ClientTimeout(total=timeout_sec)

    async def page(self, collection: str) -> Page | None:
        """None — на сайте коллекция не показана."""
        async with self._session.get(f"{self._base}/{collection}", timeout=self._timeout) as response:
            if response.status == 404:
                return None
            response.raise_for_status()
            found = await response.json(content_type=None)
        url, twitter, image = (found.get(field) for field in ("url", "twitter", "image")) \
            if isinstance(found, dict) else (None,) * 3
        if web_url(url) is None or not url.startswith(SITE):
            return None
        return Page(url, f"https://x.com/{twitter}" if re.fullmatch(r"\w{1,15}", str(twitter), re.ASCII) else None,
                    web_url(image))

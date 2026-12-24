"""Volt: рынок коллекций Solana — floor, объём и продажи по адресу коллекции в сети, без ключа.

Открытый API для программ: https://www.volt3.io/developers, без ключа около 600 запросов в минуту. Сверено живьём
23.12.2026 на AIRC Agents (52 продажи, 4.9 SOL). Мелкие коллекции он не считает: пусто значит «неизвестно», а не «продаж
нет».
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import aiohttp

from solmon.metadata import web_url

BASE_URL = "https://api.volt3.io/v1"


@dataclass(frozen=True)
class Listing:
    name: str | None = None
    image_url: str | None = None
    floor: float | None = None          # SOL, вместе с комиссиями покупателя
    volume_7d: float | None = None      # SOL; 0 — продаж не было, None — неизвестно
    sales_7d: int | None = None


class Volt:
    def __init__(self, session: aiohttp.ClientSession, *, base_url: str = BASE_URL, timeout_sec: float = 15):
        self._session, self._base = session, base_url
        self._timeout = aiohttp.ClientTimeout(total=timeout_sec)

    async def collection(self, address: str) -> Listing | None:
        """None — такой коллекции Volt не знает; отказ — исключение."""
        async with self._session.get(f"{self._base}/collections/{address}", timeout=self._timeout) as response:
            if response.status == 404:
                return None
            response.raise_for_status()
            found = await response.json(content_type=None)
        if not isinstance(found, dict):
            return None
        name = found.get("name")
        sales = _week(found.get("sales"))
        return Listing(name=name if isinstance(name, str) and name.strip() else None,
                       image_url=web_url(found.get("image_url")),
                       floor=_number(found.get("floor_all_in_sol")) or None, volume_7d=_week(found.get("volume_sol")),
                       sales_7d=int(sales) if sales is not None else None)


def _week(told: Any) -> float | None:
    return _number(told.get("7d")) if isinstance(told, dict) else None


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None

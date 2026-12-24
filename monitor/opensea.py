"""Что известно о коллекции: имя, картинка, сайт, рынок."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CollectionInfo:
    slug: str
    name: str | None = None
    image_url: str | None = None
    opensea_url: str | None = None
    twitter_url: str | None = None
    total_supply: int | None = None
    floor_price: float | None = None
    floor_symbol: str | None = None
    standard: str | None = None       # contract_standard из /chain/{chain}/contract: erc721, erc1155, erc20
    volume_24h: float | None = None
    volume_total: float | None = None
    volume_symbol: str | None = None
    project_url: str | None = None    # сайт из профиля: пишет владелец коллекции, OpenSea его не проверяет


@dataclass(frozen=True)
class Drop:
    """Минт на самой OpenSea."""

    minting: bool                     # идёт прямо сейчас
    allowlist: bool                   # идёт, но только для кошельков из списка
    upcoming: bool                    # перерыв между стадиями: следующая назначена
    sold_out: bool




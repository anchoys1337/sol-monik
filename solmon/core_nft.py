"""NFT стандарта Metaplex Core: счёт коллекции, минты и автомат Core Candy Machine.

Раскладка счетов сверена на живом минте STICKVERSE 22.12.2026 (307 из 555). Счёт коллекции меняется при каждом минте и
несёт точный счётчик `num_minted`, поэтому одна подписка на коллекции Core видит все минты сети без единого запроса.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass

from solmon.base58 import b58decode, b58encode
from solmon.fingerprint import CORE
from solmon.parse import Tx

CORE_MACHINE = "CMACYFENjoBMHzapRXyo1JZkVS6EtaDDzkjMrmQLvr4J"
COLLECTION_KEY = 5                      # первый байт счёта: 1 — NFT, 5 — коллекция
CREATE = frozenset({0, 20})             # CreateV1, CreateV2 — первый байт данных инструкции
BUBBLEGUM = "BGUMAp9Gq7iTEuizy4pqaxsTyUCBK68MDfK752saRPUY"
MINT_V2 = bytes.fromhex("78791792ad6ec7cd")     # сжатая NFT в коллекцию Core; места счетов сверены на 50 минтах
_LEAF_OWNER, _LEAF_COLLECTION = 4, 7
_COLLECTION, _AUTHORITY, _PAYER, _OWNER = range(1, 5)
TEXT_MAX = 1024
SANE_SUPPLY = 10_000_000                # больше — это «без лимита», а не выпуск


@dataclass(frozen=True)
class CoreCollection:
    authority: str
    name: str
    uri: str
    minted: int                         # за всё время, сожжённые не вычитаются
    size: int


@dataclass(frozen=True)
class CoreMint:
    collection: str | None
    owner: str
    payer: str                          # кто платил комиссию: у минта через сервер это сервер
    compressed: bool = False            # сжатая NFT почти бесплатна, ими рассылают спам


def parse_collection(data: bytes) -> CoreCollection | None:
    if len(data) < 49 or data[0] != COLLECTION_KEY:
        return None
    try:
        name, at = read_text(data, 33)
        uri, at = read_text(data, at)
        minted, size = struct.unpack_from("<II", data, at)
    except (struct.error, ValueError):
        return None
    return CoreCollection(authority=b58encode(data[1:33]), name=name, uri=uri, minted=minted, size=size)


def read_text(data: bytes, at: int) -> tuple[str, int]:
    size, = struct.unpack_from("<I", data, at)
    end = at + 4 + size
    if size > TEXT_MAX or end > len(data):
        raise ValueError("строка длиннее счёта")
    return data[at + 4:end].decode("utf-8", errors="replace"), end


def mints_in(tx: Tx) -> list[CoreMint]:
    if not tx.ok or CORE not in tx.programs:
        return []
    found = _compressed(tx) if BUBBLEGUM in tx.programs else []
    for ins in tx.instructions:
        if ins.program != CORE or len(ins.accounts) <= _OWNER or _kind(ins.data) not in CREATE:
            continue
        # Пропущенный необязательный счёт Core обозначает собственным адресом; владелец по умолчанию — кто минтит.
        named = [None if account == CORE else account for account in ins.accounts]
        found.append(CoreMint(collection=named[_COLLECTION], payer=tx.payer,
                              owner=named[_OWNER] or named[_AUTHORITY] or named[_PAYER] or tx.payer))
    return found


def _compressed(tx: Tx) -> list[CoreMint]:
    found = []
    for ins in tx.instructions:
        if ins.program != BUBBLEGUM or len(ins.accounts) <= _LEAF_COLLECTION or _head(ins.data) != MINT_V2:
            continue
        collection = ins.accounts[_LEAF_COLLECTION]
        found.append(CoreMint(collection=None if collection == BUBBLEGUM else collection,
                              owner=ins.accounts[_LEAF_OWNER], payer=tx.payer, compressed=True))
    return found


def _head(data: str) -> bytes:
    try:
        return b58decode(data)[:8]
    except ValueError:
        return b""


def _kind(data: str) -> int:
    try:
        raw = b58decode(data)
    except ValueError:
        return -1
    return raw[0] if raw else -1


def machine_of(tx: Tx) -> str | None:
    """Автомат, через который минтят: первый счёт его инструкции MintAsset."""
    return next((ins.accounts[0] for ins in tx.instructions if ins.program == CORE_MACHINE and ins.accounts), None)


def candy_supply(data: bytes) -> tuple[int, int | None] | None:
    """(выдано, всего) из счёта автомата. Всего None — лимита нет."""
    if len(data) < 120:
        return None
    redeemed, available = struct.unpack_from("<QQ", data, 104)
    return redeemed, available if 0 < available <= SANE_SUPPLY else None

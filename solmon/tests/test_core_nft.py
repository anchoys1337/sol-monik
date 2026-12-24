"""Metaplex Core: счёт коллекции, минты в транзакции, лимит автомата Core Candy Machine."""

from __future__ import annotations

import base64
import dataclasses
import json
import struct

import pytest

from solmon.base58 import b58decode, b58encode
from solmon.core_nft import CoreMint, candy_supply, machine_of, mints_in, parse_collection
from solmon.parse import parse_tx
from solmon.tests.conftest import FIXTURES

STICKVERSE = "36QPLjo8EtXBcMwhZQ1dz458dTUzvBYHeXQDj7Pr5GNx"
MACHINE = "Eg6JeJQyHZXrJCCZ6uaH3FzGc2npvfHQZNYKec4qT83P"


@pytest.fixture(scope="module")
def accounts() -> dict[str, bytes]:
    data = json.loads((FIXTURES / "core_accounts.json").read_text(encoding="utf-8"))
    return {name: base64.b64decode(item["data"]) for name, item in data.items()}


@pytest.fixture
def tx(raw_txs):
    return lambda name: parse_tx(raw_txs[name]["tx"], raw_txs[name]["slot"], raw_txs[name]["blockTime"])


def test_collection_account_gives_name_and_counter(accounts):
    found = parse_collection(accounts["collection"])
    assert (found.name, found.minted, found.size) == ("STICKVERSE", 307, 307)
    assert found.uri == "https://gateway.irys.xyz/2wvbK7x1h7VJLgUpzqriXvAFi4zxvfRCeJtaSae8CPH2"


def test_asset_account_is_not_a_collection(accounts):
    asset = b"\x01" + accounts["collection"][1:]            # первый байт — вид счёта: 1 — сама NFT, 5 — коллекция
    assert parse_collection(asset) is None


@pytest.mark.parametrize("data", [b"", b"\x05", b"\x05" + b"\0" * 32 + struct.pack("<I", 10 ** 9), b"\x05" * 60])
def test_truncated_account_is_skipped(data):
    assert parse_collection(data) is None


def test_mint_through_candy_guard_names_the_minter(tx):
    [mint] = mints_in(tx("core_guard_mint"))
    assert mint.collection == STICKVERSE
    assert mint.owner == mint.payer == "3Ce8XSynFTwvExAaXmhQ6pH5ZcHdYyfZjtZjcRD1g3ox"


def test_mint_by_a_server_belongs_to_the_receiver(tx):
    """Phygitals минтит сервер, а штука достаётся покупателю: людей считать надо по владельцам."""
    [mint] = mints_in(tx("core_server_mint"))
    assert mint.payer == "mGrEwYbMo98b6koTfy9pSfFJA1FZoxFxY7kjcsKf9C5"
    assert mint.owner == "62Q9eeDY3eM8A5CnprBGYMPShdBjAzdpBdr71QHsS8dS"


def test_transfer_is_not_a_mint(tx):
    assert mints_in(tx("core_transfer")) == []


def test_failed_mint_is_not_a_mint(tx):
    assert mints_in(dataclasses.replace(tx("core_guard_mint"), ok=False)) == []


def test_machine_and_its_supply(tx, accounts):
    assert machine_of(tx("core_guard_mint")) == MACHINE
    assert machine_of(tx("core_server_mint")) is None
    assert candy_supply(accounts["candy_machine"]) == (307, 555)


def test_open_edition_has_no_limit(accounts):
    """Лимит «без лимита» автоматы пишут как огромное число: полоска из него не получится."""
    data = accounts["candy_machine"]
    assert candy_supply(data[:112] + struct.pack("<Q", 4_000_000_000) + data[120:]) == (307, None)
    assert candy_supply(b"\0" * 20) is None


def test_missing_owner_falls_back_to_the_payer(tx):
    """Необязательные счета Core заменяет своим адресом: он не владелец."""
    guard = tx("core_guard_mint")
    core = guard.accounts[guard.accounts.index("CoREENxT6tW1HoK8ypY1SxRMZTcVPm7R94rH4PZNhX7d")]
    changed = tuple(dataclasses.replace(i, accounts=(*i.accounts[:2], core, i.accounts[3], core, *i.accounts[5:]))
                    if i.program == core else i for i in guard.instructions)
    [mint] = mints_in(dataclasses.replace(guard, instructions=changed))
    assert mint.owner == guard.payer


def test_unknown_core_instruction_is_ignored(tx):
    guard = tx("core_guard_mint")
    changed = tuple(dataclasses.replace(i, data=b58encode(b"\x0e" + b"\0" * 8)) if i.program.startswith("CoREENx") else i
                    for i in guard.instructions)
    assert mints_in(dataclasses.replace(guard, instructions=changed)) == []


def test_compressed_mint_into_a_core_collection(tx):
    """Bubblegum V2: коллекция — обычный счёт Core, и её счётчик растёт от сжатых NFT тоже."""
    [mint] = mints_in(tx("bubblegum_v2_mint"))
    assert mint == CoreMint(compressed=True, collection="CntJ4dzipTBhpbAHQahcbriGh9b8xffJZJEUPapRf1Nc",
                            owner="9Mt2vXRTRDCvDJMBkuGSUmwMrRAnWE6M7wfekMCUVkba",
                            payer="GHDHUm2YiiUoTBxt3P7ZBQaPfogNXAHpUxwoYZSUoscn")


def test_other_calls_with_compressed_nfts_are_not_mints(tx):
    """Перевод и сжигание называют ту же коллекцию: отличает их только номер инструкции."""
    sample = tx("bubblegum_v2_mint")
    changed = tuple(dataclasses.replace(i, data=b58encode(b"\x01" * 8 + b58decode(i.data)[8:]))
                    if i.program.startswith("BGUM") else i for i in sample.instructions)
    assert mints_in(dataclasses.replace(sample, instructions=changed)) == []


def test_old_compressed_mint_has_no_core_collection(tx):
    assert mints_in(tx("bubblegum_mint")) == []

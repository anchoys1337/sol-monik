"""base58 и проверка «это кошелёк»: адреса программ (PDA) на кривую не попадают, и только так их отличают от людей."""

from __future__ import annotations

import pytest

from solmon.base58 import b58decode, b58encode, is_address, is_wallet

AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"
SERVER = "DtDsHXn7SwaLjtkzoLVMLRyuVLtRC8KYp7j5e5x8w2BV"          # подписывает минты AIRC-20
HOLDER_PDA = "DXU2KtkR9zidKGahNyC5n3NWNdhsdjc9YGQSY7MYcA33"      # счёт holder, заведённый программой


def test_round_trip_keeps_leading_zero_bytes():
    raw = b"\x00\x00\x01\x02\xff"
    assert b58decode(b58encode(raw)) == raw


def test_system_program_is_thirty_two_zero_bytes():
    assert b58decode("11111111111111111111111111111111") == bytes(32)
    assert b58encode(bytes(32)) == "1" * 32


def test_known_address_decodes_to_thirty_two_bytes():
    assert len(b58decode(AIRC)) == 32
    assert b58encode(b58decode(AIRC)) == AIRC


@pytest.mark.parametrize("bad", ["0OIl", "привет", "abc def"])
def test_foreign_characters_are_rejected(bad):
    with pytest.raises(ValueError):
        b58decode(bad)


@pytest.mark.parametrize("value,expected", [
    (AIRC, True), ("11111111111111111111111111111111", True), ("0x5fbdb2315678afecb367f032d93f642f64180aa3", False),
    ("airc", False), ("", False), (None, False), ("z" * 44, False),      # 44 знака «z» — больше 32 байт
])
def test_is_address(value, expected):
    assert is_address(value) is expected


def test_wallet_is_on_the_curve_and_program_account_is_not():
    assert is_wallet(SERVER)
    assert not is_wallet(HOLDER_PDA)


def test_garbage_is_not_a_wallet():
    assert not is_wallet("airc")

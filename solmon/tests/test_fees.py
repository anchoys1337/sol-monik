"""Доплата за скорость: приоритетная комиссия и чаевые Jito, без базовых 5000 за подпись."""

from __future__ import annotations

import dataclasses

import pytest

from solmon.fees import extra_fee
from solmon.parse import parse_tx


@pytest.fixture
def tx(raw_txs):
    return lambda name: parse_tx(raw_txs[name]["tx"], 1, 1)


def test_race_mint_pays_for_speed(tx):
    """TOPU, 18.06.2025 14:00 UTC: три подписи по 5000 лампортов и 0.003 SOL сверху."""
    assert extra_fee(tx("core_race_mint")) == 3_000_000


def test_failed_transaction_has_paid_too(tx):
    assert extra_fee(tx("core_race_failed")) == 3_000_000


def test_base_fee_is_not_an_extra(tx):
    plain = dataclasses.replace(tx("core_race_mint"), fee=15_000)
    assert extra_fee(plain) == 0


def test_jito_tip_counts(tx):
    """Приоритетной комиссии здесь 1 лампорт, а валидатору отдали 3020 переводом."""
    assert extra_fee(tx("jito_tip")) == 3021

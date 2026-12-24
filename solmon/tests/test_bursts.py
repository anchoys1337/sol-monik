"""Молодые программы в выборке блоков: кого пора проверить запросами."""

from __future__ import annotations

import pytest

from solmon.crowd import Trace
from solmon.detectors.bursts import ProgramBursts


@pytest.fixture
def bursts():
    return ProgramBursts(window_sec=600, min_hits=3, recheck_sec=600)


def seen(bursts, *hits, program="p"):
    for ts, payer, *recipients in hits:
        bursts.observe(ts, program, Trace(payer, frozenset((("mint", 2), who) for who in recipients)))


def test_three_hits_within_the_window_make_a_suspect(bursts):
    seen(bursts, (0, "a"), (100, "b"))
    assert bursts.suspects(100) == []
    seen(bursts, (200, "a"))
    assert bursts.suspects(200) == ["p"]


def test_old_hits_are_forgotten(bursts):
    seen(bursts, (0, "a"), (100, "b"), (650, "c"))
    assert bursts.suspects(650) == []


def test_suspect_is_not_checked_again_too_soon(bursts):
    seen(bursts, (0, "a"), (1, "b"), (2, "c"))
    assert bursts.suspects(2) == ["p"]
    seen(bursts, (300, "d"))
    assert bursts.suspects(300) == []
    seen(bursts, (602, "a"), (603, "b"), (604, "c"))
    assert bursts.suspects(604) == ["p"]


def test_most_active_first(bursts):
    seen(bursts, *[(i, f"w{i}") for i in range(3)], program="quiet")
    seen(bursts, *[(i, f"w{i}") for i in range(9)], program="loud")
    assert bursts.suspects(9) == ["loud", "quiet"]


def test_single_wallet_is_never_a_suspect(bursts):
    """Бот одного кошелька шлёт тысячи транзакций: 21–22.12 такие проверялись бы каждые десять минут по 16 запросов."""
    seen(bursts, *[(i, "bot") for i in range(50)])
    assert bursts.suspects(50) == []


def test_server_minting_to_different_people_is_a_suspect(bursts):
    seen(bursts, *[(i, "server", "same") for i in range(5)])
    assert bursts.suspects(5) == []
    seen(bursts, (6, "server", "another"))
    assert bursts.suspects(6) == ["p"]


def test_failed_check_can_be_repeated_at_once(bursts):
    seen(bursts, (0, "a"), (1, "b"), (2, "c"))
    assert bursts.suspects(2) == ["p"]
    bursts.retry("p")
    assert bursts.suspects(3) == ["p"]

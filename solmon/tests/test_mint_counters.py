"""Минты NFT по счётчику коллекции Core: толпа за пять минут, а не конвейер."""

from __future__ import annotations

import pytest

from solmon.core_nft import CoreCollection
from solmon.detectors.mints import MintCounters

A, B = "36QPLjo8EtXBcMwhZQ1dz458dTUzvBYHeXQDj7Pr5GNx", "phygZDQZJZVHvJGYPGoKPYUtXw7mstSYtTtcuh8LJcC"


def collection(minted, name="STICKVERSE"):
    return CoreCollection(authority="x", name=name, uri="https://e", minted=minted, size=minted)


@pytest.fixture
def counters():
    ready = MintCounters(window_sec=300, min_mints=20, ratio=3, max_minted=100_000)
    ready.feed_started(0)
    return ready


def feed(counters, minted, *, start, step, address=A):
    """Счётчик проходит значения minted через step секунд; возвращает (заминчено, минтов за окно) для всплесков."""
    out = []
    for i, value in enumerate(minted):
        burst = counters.observe(start + i * step, address, collection(value))
        if burst is not None:
            out.append((value, burst.minted_in_window))
    return out


def test_twenty_mints_in_five_minutes_are_a_burst(counters):
    assert feed(counters, range(1, 25), start=1000, step=10)[0] == (20, 20)


def test_slow_mint_is_silent(counters):
    assert feed(counters, range(1, 60), start=1000, step=30) == []


def test_burst_view_carries_the_collection(counters):
    for i in range(1, 21):
        burst = counters.observe(1000 + i, A, collection(300 + i))
    assert (burst.address, burst.collection.name, burst.collection.minted) == (A, "STICKVERSE", 320)
    assert burst.window_start == 1001


def test_first_notice_right_after_connecting_says_nothing_about_the_rate():
    """Подписка только открылась: 5 000 уже заминчено, но когда — неизвестно."""
    fresh = MintCounters(window_sec=300, min_mints=20, ratio=3, max_minted=100_000)
    fresh.feed_started(1000)
    assert feed(fresh, [5000, 5010], start=1010, step=5) == []
    assert feed(fresh, [5020], start=1030, step=5) == [(5020, 20)]


def test_several_mints_between_notices_are_all_counted(counters):
    assert feed(counters, [1, 8, 21], start=1000, step=30) == [(21, 21)]


def test_conveyor_is_not_news(counters):
    """Sorare и Phygitals минтят весь день одним темпом: это работа сервиса, а не событие."""
    assert feed(counters, range(50_000, 50_000 + 25 * 48), start=1000, step=12, address=B)[60:] == []


def test_conveyor_that_speeds_up_is_news(counters):
    feed(counters, range(1000, 1000 + 25 * 36), start=1000, step=12)          # три часа по 25 за окно
    late = feed(counters, range(1900, 2100), start=1000 + 900 * 12, step=1)
    assert late and late[0][1] >= 75


def test_steady_new_mint_stays_news(counters):
    """Норма — для старых коллекций. Новую минтят ровно третий час, и карточку надо довести до «разобрали 90%»."""
    seen = feed(counters, range(1, 1 + 25 * 15), start=1000, step=12)
    assert seen[-1][0] == 375


def test_huge_collections_are_ignored(counters):
    assert feed(counters, range(3_343_500, 3_343_600), start=1000, step=1) == []


def test_gap_in_the_feed_is_not_a_burst(counters):
    """Связи не было три часа: 300 минтов за это время — не 300 минтов за пять минут."""
    feed(counters, range(100, 110), start=1000, step=60)
    counters.feed_started(12_000)
    assert feed(counters, [410, 412], start=12_010, step=10) == []


def test_long_window_survives_a_longer_gap():
    """Счётчик абсолютный: пять минут без связи не меняют того, сколько заминчено за час."""
    hourly = MintCounters(window_sec=3600, min_mints=10, ratio=3, max_minted=100_000)
    hourly.feed_started(0)
    assert feed(hourly, range(1, 7), start=5000, step=60) == []
    hourly.feed_started(5600)
    assert feed(hourly, [10], start=5610, step=1) == [(10, 10)]


def test_short_reconnect_keeps_the_count(counters):
    feed(counters, range(1, 15), start=1000, step=5)
    counters.feed_started(1080)
    assert feed(counters, range(15, 21), start=1085, step=5) == [(20, 20)]


def test_burned_items_do_not_make_negative_counts(counters):
    assert feed(counters, [500, 400, 401], start=1000, step=5) == []


def test_collections_silent_for_a_day_are_forgotten(counters):
    """Новых коллекций десятки в час, а процесс живёт неделями: без забывания память только росла бы."""
    for i in range(50):
        counters.observe(1000 + i, f"c{i}", collection(5))
    counters.observe(1000 + 80_000, B, collection(5))
    assert counters.tracked == 51                       # меньше суток тишины — норма коллекции ещё нужна
    counters.observe(1000 + 2 * 86400, A, collection(5))
    assert counters.tracked == 1


def test_forgotten_collection_is_news_when_people_come_back(counters):
    feed(counters, range(4000, 4010), start=1000, step=10)
    counters.observe(1000 + 2 * 86400, B, collection(5))
    back = feed(counters, range(4010, 4040), start=1010 + 2 * 86400, step=5)
    assert back[0] == (4029, 20)

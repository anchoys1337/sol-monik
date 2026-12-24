"""Волна минта инскрипции: когда о ней пора сказать и когда повторить."""

from __future__ import annotations

import dataclasses

import pytest

from monitor.inscriptions import Inscription
from solmon.detectors.waves import InscriptionWaves
from solmon.inscribe import MEMO_PROGRAMS, Found

PROGRAM = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"


def mint(who, *, op="mint", tick="airc", number=None, limit=None):
    return Found(program=PROGRAM, recipient=str(who), number=number,
                 inscription=Inscription(protocol="airc-20", op=op, tick=tick, amt="1000", max=limit))


def run(waves, people, *, start=0, step=1, **kwargs):
    """По одному минту на человека; возвращает (номер человека, волна) для каждого сообщения."""
    out = []
    for i, who in enumerate(people):
        ts = start + i * step
        waves.observe(ts, f"sig{ts}", mint(who, **kwargs))
        out += [(i + 1, wave) for wave in waves.due(ts)]
    return out


@pytest.fixture
def waves():
    return InscriptionWaves(window_sec=3600, levels=(10, 50), growth=2, forget_sec=86400)


def test_silent_until_the_first_level(waves):
    assert run(waves, range(9)) == []


def test_messages_come_at_10_50_and_then_on_doubling(waves):
    """На эталоне это 14:12 — десять получателей за час, — а дальше как на EVM: 50, 100, 200."""
    assert [n for n, _ in run(waves, range(420))] == [10, 50, 100, 200, 400]


def test_repeated_mints_of_one_person_are_one_minter(waves):
    assert run(waves, [1, 2, 3] * 30) == []


def test_view_describes_the_wave(waves):
    [(_, wave)] = run(waves, range(10), start=1000, step=60, number=885)
    assert (wave.key, wave.program, wave.minters, wave.mints) == (f"airc-20:airc:{PROGRAM}", PROGRAM, 10, 10)
    assert (wave.first_ts, wave.last_ts, wave.amount, wave.number) == (1000, 1540, "1000", 885)
    assert wave.previous == 0 and not wave.partial and len(wave.signatures) == 3


def test_people_leave_with_the_window(waves):
    assert run(waves, range(9)) == []
    assert run(waves, range(100, 109), start=4000) == []        # прошлые девять вышли из часа


def test_sample_counts_mints_but_not_people(waves):
    """Из 300 минтов за минуту прочитаны 10: минтов 300, а людей — не меньше десяти."""
    for i in range(10):
        waves.observe(i, f"s{i}", mint(i), weight=30)
    [wave] = waves.due(10)
    assert (wave.mints, wave.minters, wave.partial) == (300, 10, True)


def test_transfers_and_listings_are_not_mints(waves):
    assert run(waves, range(60), op="transfer") == []


def test_deploy_tells_the_supply(waves):
    waves.observe(0, "d", mint("author", op="deploy", limit="21000000"))
    [(_, wave)] = run(waves, range(10), start=1)
    assert wave.supply == "21000000"


def test_tickers_are_separate_waves(waves):
    for i in range(9):
        waves.observe(i, f"a{i}", mint(i, tick="AAA"))
        waves.observe(i, f"b{i}", mint(i + 50, tick="BBB"))
    assert waves.due(10) == []


def test_level_from_before_the_restart_is_not_repeated(waves):
    waves.restore(f"airc-20:airc:{PROGRAM}", 50, at=0)
    assert [n for n, _ in run(waves, range(120))] == [100]


def test_wave_after_a_quiet_day_is_news_again(waves):
    run(waves, range(10))
    assert [n for n, _ in run(waves, range(10), start=2 * 86400)] == [10]


def test_jump_over_several_levels_is_one_message(waves):
    for i in range(130):
        waves.observe(1, f"s{i}", mint(i))
    [wave] = waves.due(1)
    assert wave.minters == 130
    assert [n for n, _ in run(waves, range(130, 300), start=2)] == [130]        # следующая — вдвое больше 130


def test_memory_is_bounded():
    waves = InscriptionWaves(window_sec=3600, levels=(10,), growth=2, forget_sec=86400, max_keys=3)
    for i in range(50):
        waves.observe(1, f"s{i}", mint(1, tick=f"T{i}"))
    assert waves.tracked == 3


def test_ticker_announced_but_never_minted_frees_its_place():
    """Объявить тикер стоит копейки. Кончись места под волны — новый минт стал бы невидимым, и молча."""
    waves = InscriptionWaves(window_sec=3600, levels=(2,), growth=2, forget_sec=86400, max_keys=3)
    for i in range(3):
        waves.observe(0, f"d{i}", mint("x", op="deploy", tick=f"junk{i}", limit="21000"))
    waves.due(86401)
    assert [n for n, _ in run(waves, range(2), start=86402)] == [2]


def test_supply_is_remembered_until_the_mint_starts(waves):
    waves.observe(0, "d", mint("x", op="deploy", limit="21000"))
    waves.due(40_000)
    [(_, wave)] = run(waves, range(10), start=80_000)
    assert wave.supply == "21000"


def test_copy_with_the_same_ticker_is_another_wave(waves):
    """22.12.2026 через шесть часов после конца минта AIRC-20 чужой кошелёк задеплоил программу с тем же текстом."""
    run(waves, range(100))
    copy = [dataclasses.replace(mint(who), program="EUNzQYi81sRLRvyiBxaJ6MjLUt4rkHoUnqWeR5XDoLD5") for who in range(10)]
    for i, found in enumerate(copy):
        waves.observe(200 + i, f"copy{i}", found)
    [wave] = waves.due(210)
    assert wave.program == "EUNzQYi81sRLRvyiBxaJ6MjLUt4rkHoUnqWeR5XDoLD5" and wave.minters == 10 and wave.previous == 0


def test_wave_of_a_copy_starts_from_the_last_level():
    """Третья программа с тикером airc, 23.12.2026: 14 минтов за пять часов, все от одного кошелька."""
    waves, asked = InscriptionWaves(window_sec=3600, levels=(5, 50), growth=2, forget_sec=86400), []
    def is_copy(program):
        asked.append(program)
        return True
    told = []
    for i in range(120):
        waves.observe(i, f"m{i}", mint(i))
        told += [(wave.minters, wave.previous) for wave in waves.due(i, is_copy=is_copy)]
    assert told == [(50, 0), (100, 50)]                 # о пяти не говорили, и ссылаться на них нельзя
    assert set(asked) == {PROGRAM}


def test_memo_mints_of_one_ticker_are_one_wave(waves):
    """Мемо-программ две, старая и новая, а инскрипция одна."""
    for i in range(10):
        waves.observe(i, f"m{i}", dataclasses.replace(mint(i), program=sorted(MEMO_PROGRAMS)[i % 2]))
    [wave] = waves.due(10)
    assert (wave.key, wave.minters) == ("airc-20:airc", 10)

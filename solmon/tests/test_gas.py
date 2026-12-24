"""Давка на минте подняла комиссии сети: когда об этом сказать и о каком минте."""

from __future__ import annotations

import dataclasses

import pytest

from solmon.base58 import b58encode
from solmon.detectors.gas import CALL, INSCRIPTION, NFT, GasSpikes
from solmon.parse import parse_tx

TOPU = "6WTgf5Gt3SHuJeHtxsHuniRMdu2kAAVJLYAcG3nTpxj4"
LAUNCHPAD = "CMZYPASGWeTz7RNGHaRJfCq2XQ5pYK6nDvVQxzkH51zb"
AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"
USUAL = 10_000_000                      # лампортов доплат на блок: в сентябре 2026 бывало от 6 до 25 млн
RUSH = 3_000_000                        # сколько доплачивали на TOPU и Retardio Cousins Classic


def wallet(i):
    return b58encode(bytes([7]) * 30 + bytes([i // 256, i % 256]))


@pytest.fixture
def pay(raw_txs):
    """Транзакция из образца: другой плательщик и другая доплата."""
    def build(who, extra, *, name="core_race_mint"):
        sample = parse_tx(raw_txs[name]["tx"], 1, 1)
        return dataclasses.replace(sample, accounts=(wallet(who), *sample.accounts[1:]),
                                   fee=5000 * len(sample.signers) + extra)
    return build


@pytest.fixture
def others(pay):
    """Остальная сеть: десять свопов, которые вместе доплачивают total."""
    return lambda total=USUAL: [pay(900 + i, total // 10, name="pump_buy") for i in range(10)]


@pytest.fixture
def gas(others):
    """Монитор уже видел обычный час."""
    detector = GasSpikes(window_sec=300, min_payers=10, ratio=2, min_blocks=20, recheck_sec=60)
    for i in range(20):
        detector.observe(800 + i * 10, others())
    return detector


def test_crowd_that_lifts_the_fees_of_the_network_is_a_spike(gas, pay, others):
    """TOPU, 18.06.2025 14:00:00 UTC: в первом же блоке 36 кошельков доплачивают по 0.003 SOL."""
    gas.observe(1000, [pay(who, RUSH) for who in range(36)] + others())
    [spike] = gas.due(1000)
    assert (spike.target, spike.kind, spike.payers, spike.since) == (TOPU, NFT, 36, 1000)
    assert (spike.per_block, spike.usual, spike.ratio) == (108_000_000, USUAL, 11.8)
    assert spike.share == pytest.approx(108 / 118)


def test_busy_mint_that_leaves_the_fees_alone_is_silent(gas, pay, others):
    """Zghire, 22.09.2026 17:00 UTC: 50 кошельков в блоке, но доплату ставил сайт, и сеть подорожала лишь в 1.7 раза."""
    gas.observe(1000, [pay(who, 140_000) for who in range(50)] + others())
    assert gas.due(1000) == []


def test_few_rich_wallets_are_not_a_crowd(gas, pay):
    gas.observe(1000, [pay(who % 9, RUSH) for who in range(90)])
    assert gas.due(1000) == []


def test_slow_race_is_gathered_over_several_blocks(gas, pay, others):
    for i in range(10):
        gas.observe(1000 + i * 20, [pay(i, 12_000_000)] + others())
    [spike] = gas.due(1180)
    assert (spike.payers, spike.since, spike.per_block) == (10, 1000, 12_000_000)


def test_blocks_without_the_mint_dilute_a_slow_race(gas, pay, others):
    """Десять кошельков за пять минут: в среднем на блок выходит немного, и сеть этого не замечает."""
    for i in range(30):
        gas.observe(1000 + i * 9, ([pay(i // 3, 12_000_000)] if i % 3 == 0 else []) + others())
    assert gas.due(1261) == []


def test_hits_older_than_the_window_do_not_count(gas, pay):
    gas.observe(1000, [pay(who, 30_000_000) for who in range(6)])
    gas.observe(1301, [pay(who, 30_000_000) for who in range(6, 11)])
    assert gas.due(1301) == []


def test_calm_phase_before_the_race_does_not_hide_it(gas, pay, others):
    """Белый список минтил пять минут по 0.0001 SOL, потом открылся публичный минт. Судить надо по последним блокам."""
    for i in range(20):
        gas.observe(1000 + i * 10, [pay(100 + i * 10 + who, 100_000) for who in range(10)] + others())
        assert gas.due(1000 + i * 10) == []
    gas.observe(1200, [pay(who, RUSH) for who in range(12)] + others())
    [spike] = gas.due(1200)
    assert (spike.payers, spike.since, spike.ratio) == (12, 1200, 4.6)


def test_price_of_speed_is_counted_by_wallets_not_by_transactions(gas, pay):
    """Сколько ставить, чтобы успеть: бот с сотней транзакций не должен говорить за всех."""
    crowd = [pay(who, 100_000) for who in range(1, 17)] + [pay(who, 1_000_000) for who in range(17, 20)]
    gas.observe(1000, crowd + [pay(0, 5_000_000) for _ in range(100)])
    [spike] = gas.due(1000)
    assert (spike.payers, spike.paid, spike.top) == (20, 100_000, 1_000_000)


# --- чей это минт --------------------------------------------------------------------------------------------

def test_failed_attempts_join_their_collection(gas, pay):
    """В 14:00:08 удачными были 71 из 333 транзакций, а платили все. Порядок в блоке не важен."""
    gas.observe(1000, [pay(who, RUSH, name="core_race_failed") for who in range(1, 15)] + [pay(0, RUSH)])
    [spike] = gas.due(1000)
    assert (spike.target, spike.payers) == (TOPU, 15)


def test_failed_trade_is_not_an_attempt(gas, pay):
    """Первые минуты после минта коллекцию ещё и перепродают, и коллекция среди счетов сделки тоже есть."""
    trades = [pay(who, RUSH, name="core_race_failed") for who in range(1, 15)]
    trades = [dataclasses.replace(tx, logs=tuple(line.replace("MintNftCore", "CoreFulfillBuy") for line in tx.logs))
              for tx in trades]
    gas.observe(1000, [pay(0, RUSH)] + trades)
    assert gas.due(1000) == []


def test_attempts_before_the_first_mint_are_told_by_the_launchpad(gas, pay):
    """Retardio Cousins Classic, 30.09.2026 21:00:00 UTC: 46 попыток, все с ошибкой «ещё не открыто». Коллекцию по ним
    найдёт проверка: удачного минта, который бы её назвал, ещё нет."""
    gas.observe(1000, [pay(who, RUSH, name="core_race_failed") for who in range(12)])
    [spike] = gas.due(1000)
    assert (spike.target, spike.kind, spike.call) == (LAUNCHPAD, CALL, "MintNftCore")
    assert spike.mints == () and len(spike.tries) == 12


def test_mint_called_through_a_bot_program_counts(gas, pay):
    """Боты зовут лаунчпад из своей программы: минт — её внутренний вызов."""
    bot = wallet(500)
    def through(tx):
        logs = (f"Program {bot} invoke [1]", f"Program {LAUNCHPAD} invoke [2]", "Program log: Instruction: MintNftCore",
                f"Program {LAUNCHPAD} failed: custom program error: 0x1782", f"Program {bot} failed: custom program error: 0x1782")
        return dataclasses.replace(tx, logs=logs, instructions=())
    gas.observe(1000, [through(pay(who, RUSH, name="core_race_failed")) for who in range(12)])
    assert [spike.target for spike in gas.due(1000)] == [LAUNCHPAD]


@pytest.mark.parametrize("call, told", [
    ("MintV2", 1), ("mint_public", 1), ("AllowlistMint", 1), ("claim_and_mint", 1), ("Inscribe", 1),
    ("GetFeesWithQuoteMint", 0), ("SwapRouteWithWhitelistedMint", 0), ("CloseOrphanedMint", 0), ("InitializeMint2", 0),
    ("CreateMint", 0), ("AddMinter", 0), ("MinterClaim", 0)])
def test_only_calls_that_mint_count(gas, pay, call, told):
    """Токен на Solana — это счёт mint, и слово есть в именах вызовов, которые ничего не минтят."""
    renamed = [pay(who, RUSH, name="core_race_failed") for who in range(12)]
    renamed = [dataclasses.replace(tx, logs=tuple(line.replace("MintNftCore", call) for line in tx.logs)) for tx in renamed]
    gas.observe(1000, renamed)
    assert len(gas.due(1000)) == told


def test_trades_are_not_a_mint(gas, pay):
    """За мемкоины дерутся комиссиями каждый день, а этот сигнал — только о минтах."""
    gas.observe(1000, [pay(who, RUSH, name="pump_buy") for who in range(40)])
    assert gas.due(1000) == []


def test_inscription_race_is_told_by_its_ticker(gas, pay):
    gas.observe(1000, [pay(who, RUSH, name="airc_mint") for who in range(12)])
    [spike] = gas.due(1000)
    assert (spike.kind, spike.target, spike.name) == (INSCRIPTION, AIRC, "airc-20 airc")


def test_program_turns_out_to_mint_an_inscription(gas, pay, others):
    """Попытка, которая упала раньше, чем программа написала JSON в лог, тикера не называет. Его назовёт первый минт."""
    def cut(tx):
        return dataclasses.replace(tx, ok=False, logs=tuple(line for line in tx.logs if "airc-20" not in line))
    gas.observe(1000, [cut(pay(who, RUSH, name="airc_mint")) for who in range(12)] + others())
    assert [(spike.kind, spike.target) for spike in gas.due(1000)] == [(CALL, AIRC)]
    gas.observe(1010, [pay(who, 10 * RUSH, name="airc_mint") for who in range(12)] + others())
    assert [(spike.kind, spike.target, spike.name) for spike in gas.due(1010)] == [(INSCRIPTION, AIRC, "airc-20 airc")]


# --- обычный уровень сети -------------------------------------------------------------------------------------

def test_when_the_whole_network_pays_more_the_mint_is_not_to_blame(pay, others):
    """В дни больших запусков дорого всем: то, что обычно было бы давкой, тонет в комиссиях сети."""
    gas = GasSpikes(window_sec=300, min_payers=10, ratio=2, min_blocks=20)
    for i in range(20):
        gas.observe(800 + i * 10, others(10 * USUAL))
    gas.observe(1000, [pay(who, RUSH) for who in range(12)] + others(10 * USUAL))
    assert gas.due(1000) == []


def test_one_whale_does_not_make_a_spike(gas, pay, others):
    """Крупнейшая доплата за 11 часов 21–22.12.2026 — 1.7 SOL одной транзакцией, а блок обычно платит 0.005."""
    gas.observe(1000, [pay(who, 100_000) for who in range(12)] + others() + [pay(800, 1_700_000_000, name="pump_buy")])
    assert gas.due(1000) == []


def test_long_race_does_not_become_the_usual_level(gas, pay, others):
    """Минт в норму не входит: на десятой минуте давки сеть всё ещё дороже обычного."""
    for i in range(60):
        gas.observe(1000 + i * 10, [pay(i * 20 + who, RUSH) for who in range(20)] + others())
    [spike] = gas.due(1590)
    assert spike.usual == USUAL


def test_usual_level_is_forgotten_in_an_hour(gas, pay, others):
    """Ночью сеть дешевле, чем вечером: норма — это последний час."""
    for i in range(60):
        gas.observe(1000 + i * 10, others())
    for i in range(20):
        gas.observe(5000 + i * 10, others(100_000_000))
    gas.observe(5200, [pay(who, RUSH) for who in range(12)] + others(100_000_000))
    assert gas.due(5200) == []


def test_without_a_known_level_nothing_is_told(pay, others):
    """Сразу после запуска сравнивать не с чем."""
    gas = GasSpikes(window_sec=300, min_payers=10, ratio=2, min_blocks=20)
    for i in range(19):
        gas.observe(800 + i * 10, others())
    gas.observe(990, [])
    gas.observe(1000, [pay(who, RUSH) for who in range(36)])
    assert [spike.usual for spike in gas.due(1000)] == [USUAL]
    fresh = GasSpikes(window_sec=300, min_payers=10, ratio=2, min_blocks=20)
    fresh.observe(1000, [pay(who, RUSH) for who in range(36)] + others())
    assert fresh.due(1000) == []


# --- повторы и память -----------------------------------------------------------------------------------------

@pytest.fixture
def block(gas, pay, others):
    """Блок, где десять кошельков доплачивают по extra. Ответ — во сколько раз дороже, если об этом пора сказать."""
    def send(ts, extra):
        gas.observe(ts, ([pay(who, extra) for who in range(10)] if extra else []) + others())
        return [spike.ratio for spike in gas.due(ts)]
    return send


def test_race_is_told_again_only_when_it_gets_hotter(block):
    assert block(1000, 2_000_000) == [3]
    assert block(1010, 3_000_000) == []                 # та же давка, минуты ещё не прошло
    assert block(1020, 14_000_000) == [15]              # впятеро дороже — это новость
    assert block(1070, 15_000_000) == []
    assert block(1080, 15_000_000) == [16]              # минута прошла, и стало ещё дороже


def test_fading_race_keeps_its_peak(block):
    """Retardio Cousins Classic: в 21:00:21 было ×89, через минуту всё разобрали. Правка затёрла бы пик числом ×2.7."""
    assert block(1000, 14_000_000) == [15]
    assert [block(1000 + i * 10, 2_000_000) for i in range(1, 30)] == [[]] * 29


def test_long_race_is_not_told_again_every_quarter_of_an_hour(block):
    assert block(1000, 14_000_000) == [15]
    assert [block(1000 + i * 10, 13_000_000) for i in range(1, 200)] == [[]] * 199


def test_next_phase_is_a_new_race(gas, pay, others, block):
    """TOPU: белый список в 13:00, публичный минт в 14:00. Вторая давка — новое сообщение, а не правка первого."""
    gas.observe(1000, [pay(who, RUSH) for who in range(12)] + others())
    [first] = gas.due(1000)
    for ts in range(1010, 1910, 10):                    # между фазами понемногу минтят
        assert block(ts, 10_000) == []
    gas.observe(1910, [pay(who, RUSH) for who in range(12)] + others())
    [second] = gas.due(1910)
    assert (first.began, second.began) == (1000, 1910)


def test_updates_belong_to_the_same_race(gas, pay, others, block):
    assert block(1000, 2_000_000) == [3]
    gas.observe(1020, [pay(who, 14_000_000) for who in range(10)] + others())
    assert [spike.began for spike in gas.due(1020)] == [1000]


# --- проверка нашла коллекцию ---------------------------------------------------------------------------------

def test_learned_collection_takes_over_the_attempts(gas, pay, others):
    """SolanaBrokers, 05.09.2026: в 16:01:03 ещё одни ошибки, в 16:01:09 первые минты. Это одна давка, а не две."""
    gas.observe(1000, [pay(who, RUSH, name="core_race_failed") for who in range(12)] + others())
    [spike] = gas.due(1000)
    gas.learn(spike.target, TOPU)
    gas.observe(1010, [pay(who, RUSH) for who in range(12)] + others())
    assert gas.due(1010) == [] and gas.tracked == 1
    gas.observe(1020, [pay(who, 10 * RUSH, name="core_race_failed") for who in range(12)] + others())
    [hotter] = gas.due(1020)
    assert (hotter.target, hotter.kind, hotter.began) == (TOPU, NFT, 1000)


def test_collection_that_started_minting_meanwhile_is_joined(gas, pay, others):
    """Пока проверка спрашивала узел, прошёл блок с первыми минтами."""
    gas.observe(1000, [pay(who, RUSH, name="core_race_failed") for who in range(12)] + others())
    [spike] = gas.due(1000)
    gas.observe(1010, [pay(who, RUSH) for who in range(12, 15)] + others())
    gas.learn(spike.target, TOPU)
    assert gas.tracked == 1
    gas.observe(1020, [pay(who, 300_000_000) for who in range(20, 25)] + others())
    [joined] = gas.due(1020)
    assert (joined.target, joined.began, joined.payers) == (TOPU, 1000, 12 + 3 + 5)


def test_learning_about_a_forgotten_race_is_harmless(gas):
    gas.learn(LAUNCHPAD, TOPU)
    assert gas.tracked == 0


# --- память ---------------------------------------------------------------------------------------------------

def test_only_fresh_transactions_are_kept_for_the_check(gas, pay):
    gas.observe(1000, [pay(who, RUSH, name="core_race_failed") for who in range(30)] + [pay(who, RUSH) for who in range(40)])
    [spike] = gas.due(1000)
    assert len(spike.mints) == len(spike.tries) == 15
    assert all(tx.ok for tx in spike.mints)


def test_memory_is_freed_after_the_window(gas, pay):
    gas.observe(1000, [pay(who, RUSH) for who in range(12)])
    gas.due(1000)
    gas.observe(1301, [])
    gas.due(1301)
    assert gas.tracked == 0

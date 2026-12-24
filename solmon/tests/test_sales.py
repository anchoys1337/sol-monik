"""Кому в выборке блоков платят разные кошельки: повод проверить адрес, ещё не алерт."""

from __future__ import annotations

import pytest

from solmon.detectors.sales import Sales
from solmon.payments import SOL, USDC, Payment

START = 1762855337                      # FIGHT Pass: первый платёж 11.11.2025 10:02:17 UTC
BLOCK_SEC = 16                          # между прочитанными блоками


def pay(sender: int, amount: int = 50_000_000, *, to: str = "продажа", token: str = USDC) -> Payment:
    return Payment(account=f"счёт {token} {to}", recipient=to, sender=f"кошелёк {sender}", token=token, amount=amount)


@pytest.fixture
def sales():
    return Sales(window_sec=3600, min_payers=3)


def seen(sales: Sales, ts: int, payment: Payment):
    """Что скажут об адресе сразу после этого платежа."""
    sales.observe(ts, payment)
    return next((sale for sale in sales.suspects(ts) if sale.account == payment.account), None)


def test_third_wallet_in_the_third_block_is_a_reason_to_check(sales):
    assert seen(sales, START, pay(1)) is None
    assert seen(sales, START + 400, pay(2)) is None
    sale = seen(sales, START + 900, pay(3))
    assert (sale.account, sale.recipient, sale.token, sale.payments) == ("счёт USDC продажа", "продажа", USDC, 3)


def test_every_next_payment_is_told_with_the_growing_count(sales):
    counts = [getattr(seen(sales, START + i * 100, pay(i)), "payments", 0) for i in range(6)]
    assert counts == [0, 0, 3, 4, 5, 6]


def test_one_block_full_of_payments_is_a_farm(sales):
    """22.12.2026 20:02 UTC: 38 кошельков прислали по 1.4985 SOL в одном блоке — хозяин собрал свои деньги."""
    assert not any(seen(sales, START, pay(i)) for i in range(38))
    assert not any(seen(sales, START + BLOCK_SEC, pay(i)) for i in range(38, 60))
    assert seen(sales, START + 2 * BLOCK_SEC, pay(60)) is not None


def test_one_wallet_paying_again_and_again_is_not_a_crowd(sales):
    assert not any(seen(sales, START + i * 60, pay(i % 2)) for i in range(20))


def test_old_payments_leave_the_window(sales):
    seen(sales, START, pay(1))
    seen(sales, START + 1800, pay(2))
    assert seen(sales, START + 3600, pay(3)) is None          # первый был ровно час назад
    assert seen(sales, START + 3700, pay(4)).payments == 3


def test_uneven_sums_are_an_exchange(sales):
    """Биржа собирает депозиты: суммы у всех свои."""
    amounts = [71_230_000, 188_121_000, 40_013_000, 1_234_567, 98_765_432]
    assert not any(seen(sales, START + i * 60, pay(i, amount)) for i, amount in enumerate(amounts))


def test_presale_with_any_round_sums_is_a_reason(sales):
    amounts = [2_000_000_000, 500_000_000, 11_000_000_000]
    assert [seen(sales, START + i * 60, pay(i, a, token=SOL)) is not None for i, a in enumerate(amounts)] == [
        False, False, True]


def test_addresses_and_coins_do_not_mix(sales):
    for i in range(2):
        assert seen(sales, START + i * 60, pay(i)) is None
        assert seen(sales, START + i * 60, pay(i, 500_000_000, token=SOL)) is None
        assert seen(sales, START + i * 60, pay(i, to="другой")) is None


def test_quiet_addresses_are_forgotten(sales):
    """В час проходит три тысячи платежей, почти все — на разные адреса."""
    for i in range(500):
        sales.observe(START + i, pay(i, to=f"адрес {i}"))
    assert sales.tracked == 500
    sales.observe(START + 2 * 3600, pay(1))
    assert sales.suspects(START + 2 * 3600) == [] and sales.tracked == 1


def test_suspect_stays_while_its_payments_are_in_the_window(sales):
    """Повод не ждёт следующего платежа: счёт по истории адреса мог дорасти до порога и без него."""
    for i in range(3):
        sales.observe(START + i * 60, pay(i))
    assert [sale.payments for sale in sales.suspects(START + 1800)] == [3]
    assert sales.suspects(START + 3600) == []

"""Платёж: кошелёк просто отправил деньги на адрес. Примеры — настоящие сборы и то, что на них похоже."""

from __future__ import annotations

import dataclasses

import pytest

from solmon.base58 import b58encode
from solmon.fees import TIP_ACCOUNTS
from solmon.parse import Instruction, parse_tx
from solmon.payments import SOL, USDC, USDT, Payment, floor_of, income, payment_in, terms_of

FLOOR = {SOL: 10_000_000, USDC: 900_000}
FIGHT, FIGHT_ACCOUNT = "3TiAJNCa97K591JfhigpenXKHjBn6pQ3B66Jj4AiwFdj", "F2dpFyfnK5cyuBtWXeEtVuK69sGv15uJrauSaxiJWA4H"
BOME = "6jfC9p4jzTBTGpMrbR8H464kNo1SBGNCW17oDETzSJrf"
SYSTEM, TOKEN = "1" * 32, "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


@pytest.fixture
def tx(raw_txs):
    return lambda name: parse_tx(raw_txs[name]["tx"], raw_txs[name]["slot"], raw_txs[name]["blockTime"])


def send(source: str, target: str, lamports: int, parent: str | None = None) -> Instruction:
    return Instruction(SYSTEM, (source, target), b58encode(b"\2\0\0\0" + lamports.to_bytes(8, "little")), parent)


def adding(tx, *instructions):
    return dataclasses.replace(tx, instructions=(*tx.instructions, *instructions))


def test_presale_payment_in_sol(tx):
    """BOME, 12.03.2024 22:04 UTC: 0.5 SOL прямо на кошелёк автора."""
    paid = payment_in(tx("pay_sol"), FLOOR)
    assert (paid.account, paid.recipient, paid.token, paid.amount) == (BOME, BOME, SOL, 500_000_000)
    assert paid.sender == tx("pay_sol").payer and not paid.sponsored


def test_x402_payment_in_usdc(tx):
    """FIGHT Pass, 11.11.2025: комиссию платит посредник x402, а отправитель — хозяин денег. История платежей лежит у
    счёта токена: у самого кошелька таких транзакций не видно."""
    paid = payment_in(tx("pay_usdc_x402"), FLOOR)
    assert (paid.account, paid.recipient, paid.token, paid.amount) == (FIGHT_ACCOUNT, FIGHT, USDC, 50_000_000)
    assert paid.sponsored and paid.x402 and paid.sender != tx("pay_usdc_x402").payer


BUDGET, MEMO = "ComputeBudget111111111111111111111111111111", "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
ATA = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"


@pytest.mark.parametrize("version, programs, is_x402", [
    (0, [BUDGET, BUDGET, TOKEN], True),
    ("legacy", [BUDGET, BUDGET, TOKEN], True),
    (0, [BUDGET, BUDGET, TOKEN, MEMO], True),               # посредник FIGHT Pass 23.12.2026
    (0, [BUDGET, BUDGET, ATA, TOKEN], True),
    (1, [TOKEN, MEMO], True),                               # в версии 1 лимит и цена лежат в заголовке
    (1, [MEMO, TOKEN], False),
    ("legacy", [TOKEN], False),                             # FBrubX…, хозяин сгоняет свои деньги
    ("legacy", [BUDGET, MEMO, TOKEN, BUDGET], False),       # Gacha: комиссию за покупателя платит само приложение
    ("legacy", [ATA, TOKEN, MEMO, BUDGET, BUDGET], False),
])
def test_x402_is_known_by_the_order_the_protocol_sets(tx, version, programs, is_x402):
    """specs/schemes/exact/scheme_exact_svm.md: лимит вычислений, их цена, перевод, пометка — и только в этом порядке."""
    source = tx("pay_usdc_x402")
    [transfer] = [ins for ins in source.instructions if ins.program == TOKEN]
    built = tuple(transfer if program == TOKEN else Instruction(program, (), "1") for program in programs)
    paid = payment_in(dataclasses.replace(source, version=version, instructions=built), FLOOR)
    assert paid.x402 is is_x402 and paid.sponsored


def test_payment_with_its_own_fee_is_not_x402(tx):
    source = tx("pay_usdc_x402")
    sender = payment_in(source, FLOOR).sender
    paid = payment_in(dataclasses.replace(source, accounts=(sender, *source.accounts)), FLOOR)
    assert not paid.sponsored and not paid.x402


def test_emptied_account_is_not_a_payment(tx):
    """BPSM7w… и 2wPsp7…, 23.12.2026: перевёл и тут же закрыл счёт — так хозяин собирает деньги с рабочих кошельков, 97
    раз из 97. В 151 платеже FIGHT Pass, BOME и SLERF такого нет ни разу."""
    source = tx("pay_usdc_x402")
    [transfer] = [ins for ins in source.instructions if ins.program == TOKEN]
    account, _, _, owner = transfer.accounts
    def closing(target, parent=None):
        return Instruction(TOKEN, (target, owner, owner), b58encode(b"\x09"), parent)
    assert payment_in(adding(source, closing(account)), FLOOR) is None
    assert payment_in(adding(source, closing(FIGHT)), FLOOR) == payment_in(source, FLOOR)      # другой свой счёт


def test_old_style_token_transfer_is_a_payment_too(tx):
    """Transfer без Checked: монеты среди счетов нет, она известна по остаткам."""
    source = tx("pay_usdc_x402")
    [checked] = [ins for ins in source.instructions if ins.program == TOKEN]
    account, _, target, owner = checked.accounts
    old = Instruction(TOKEN, (account, target, owner), b58encode(b"\3" + (50_000_000).to_bytes(8, "little")))
    was = dataclasses.replace(payment_in(source, FLOOR), x402=False)
    budget = tuple(ins for ins in source.instructions if ins.program != TOKEN)
    assert payment_in(dataclasses.replace(source, instructions=(*budget, old)), FLOOR) == was


@pytest.mark.parametrize("name", ["pump_buy", "airc_mint", "core_guard_mint", "failed"])
def test_transaction_with_another_purpose_is_not_a_payment(tx, name):
    """Обмен и минт тоже переводят деньги, но позвали ради другого."""
    assert payment_in(tx(name), {SOL: 1, USDC: 1}) is None


def test_failed_payment_is_not_a_payment(tx):
    assert payment_in(dataclasses.replace(tx("pay_sol"), ok=False), FLOOR) is None


def test_dust_is_not_a_payment(tx):
    """Рассылка по 0.000001 SOL забивала адрес SLERF: 2 211 транзакций за час, платежей из них треть."""
    paid = tx("pay_sol")
    assert payment_in(paid, {SOL: 500_000_000}) is not None
    assert payment_in(paid, {SOL: 500_000_001}) is None


def test_floor_is_set_in_coins_and_dollars():
    assert floor_of(min_sol=0.01, min_usd=0.9) == {SOL: 10_000_000, USDC: 900_000, USDT: 900_000}


def test_fee_of_the_service_is_not_the_payment(tx):
    """Сервис берёт свою долю вторым переводом: платёж — больший из двух."""
    paid = tx("pay_sol")
    split = adding(paid, send(paid.payer, FIGHT, 25_000_000))
    assert payment_in(split, FLOOR).recipient == BOME
    assert payment_in(adding(paid, send(paid.payer, FIGHT, 600_000_000)), FLOOR).recipient == FIGHT


def test_handing_out_to_many_is_not_a_payment(tx):
    paid = tx("pay_sol")
    others = [send(paid.payer, b58encode(bytes([9]) * 31 + bytes([i])), 100_000_000) for i in range(3)]
    assert payment_in(adding(paid, *others[:2]), FLOOR).recipient == BOME
    assert payment_in(adding(paid, *others), FLOOR) is None


def test_tips_and_transfers_to_oneself_do_not_count(tx):
    paid = tx("pay_sol")
    noise = [send(paid.payer, sorted(TIP_ACCOUNTS)[0], 900_000_000), send(paid.payer, paid.payer, 900_000_000)]
    assert payment_in(adding(paid, *noise), FLOOR).amount == 500_000_000
    assert payment_in(dataclasses.replace(paid, instructions=tuple(noise)), FLOOR) is None


def test_transfer_made_by_a_program_is_not_the_senders(tx):
    paid = tx("pay_sol")
    inner = dataclasses.replace(paid, instructions=(send(paid.payer, BOME, 500_000_000, parent=TOKEN),))
    assert payment_in(inner, FLOOR) is None


@pytest.mark.parametrize("data", ["", "0OIl", b58encode(b"\2\0\0\0"), b58encode(b"\3" * 40)])
def test_strange_calls_do_not_break_the_parser(tx, data):
    odd = [Instruction(program, accounts, data) for program in (SYSTEM, TOKEN) for accounts in ((), ("a",), ("a",) * 9)]
    assert payment_in(dataclasses.replace(tx("pay_sol"), instructions=tuple(odd)), FLOOR) is None


def test_token_that_is_not_money_is_ignored(tx):
    source = tx("pay_usdc_x402")
    foreign = dataclasses.replace(source, tokens={account: held._replace(mint=BOME)
                                                  for account, held in source.tokens.items()})
    assert payment_in(foreign, FLOOR) is None


# --- сколько пришло на счёт --------------------------------------------------------------------------

def test_income_is_what_the_account_gained(tx):
    assert income(tx("pay_sol"), BOME) == 500_000_000
    assert income(tx("pay_usdc_x402"), FIGHT_ACCOUNT) == 50_000_000
    assert income(tx("pay_sol"), tx("pay_sol").payer) < 0
    assert income(tx("pay_sol"), FIGHT) == 0


# --- почём платят ------------------------------------------------------------------------------------

def sol(*amounts: float) -> list[int]:
    return [round(amount * 1e9) for amount in amounts]


def test_one_price_for_everybody():
    terms = terms_of(sol(*[0.5] * 9, 0.7123), 10)
    assert terms.unit == 500_000_000 and terms.multiples == ((1, 9),)


def test_several_pieces_at_the_same_price():
    """Берут и по две, и по пять штук: цена — та сумма, которой кратны остальные."""
    terms = terms_of(sol(0.1, 0.1, 0.1, 0.2, 0.2, 0.2, 0.2, 0.5, 1.0, 0.1), 10)
    assert terms.unit == 100_000_000 and dict(terms.multiples) == {1: 4, 2: 4, 5: 1, 10: 1}


def test_presale_without_a_price():
    """BOME: «No exact price» — каждый шлёт сколько хочет, но люди называют круглые суммы."""
    terms = terms_of(sol(2, 0.5, 1, 0.1, 11, 0.34, 2.7, 12, 0.98, 0.013518994), 10)
    assert terms.unit is None and (terms.low, terms.high) == (100_000_000, 12_000_000_000)
    assert terms.common[0][1] == 1


# Все 114 платежей BOME за первые 51 минуту, по порядку: люди шлют «две», «полторы», «ноль тридцать пять», а кто-то —
# 0.420696969 и 7.77
BOME_SUMS = [
    0.69, 0.1337, 2, 0.420696969, 0.68, 1.3, 0.25, 1, 2, 2, 2, 0.7, 2, 24, 0.035, 0.5, 1.069, 1.95, 0.5, 0.1, 1, 2, 6,
    0.45, 0.15, 1, 0.45, 2, 20, 0.6942069, 1.39, 0.5, 0.9, 0.05, 0.3, 4.4, 3.5, 5, 1.5, 0.2, 0.305, 6.9, 0.1, 1.1, 0.7,
    0.5, 0.5, 1, 0.5, 4, 3.69, 0.5, 0.5069, 0.1, 1, 1, 1, 2, 1, 0.09, 1, 1, 6.5, 1.19, 0.7, 1.2, 10, 0.269, 1, 0.69,
    0.169, 1, 1.0088, 1, 2, 5, 4.1, 0.5, 0.419880645, 0.25, 0.75, 0.5, 0.8, 33.5, 2, 2, 0.5, 1.5, 2, 2, 0.1, 0.2, 1.8,
    0.1, 0.40827, 2, 1, 1, 0.555, 0.35, 7, 2, 0.25, 7.77, 0.5, 0.15, 3, 0.98, 0.3, 1.305776826, 0.5, 1, 17.3, 0.02]


@pytest.mark.parametrize("start", range(5))
def test_any_sample_of_the_real_presale_fits(start):
    """Проверка видит 20 платежей из сотни, и какие именно — дело случая. С долей 0.8 каждая третья выборка не прошла бы."""
    sample = sol(*BOME_SUMS[start::5])
    assert terms_of(sample, len(sample)).unit is None


def test_one_sum_is_a_price_or_nothing():
    """Без цены — это когда суммы у всех разные: «по 1–1 SOL» на карточке не напишешь."""
    assert terms_of(sol(*[1] * 15, *[0.71234 + i / 1e5 for i in range(5)]), 20) is None


@pytest.mark.parametrize("sums", [
    [9.96] * 5 + [9.97] * 3 + [9.84] * 2 + [9.24, 9.87, 7.96, 8.7, 4],
    [3] * 8 + [2] * 6 + [10] * 4 + [1, 5] + [2.424, 9.972, 301.55, 18.1056, 46.945, 3.623, 17.115, 23.234, 31.55, 5.35]])
def test_cents_are_not_round_sums(sums):
    """FBrubX… и ночная волна 8FnDse…, 23.12.2026: остатки кошельков, а не взносы. Трёх цифр для «круглой» много."""
    amounts = [round(amount * 1e6) for amount in sums]
    assert terms_of(amounts, len(amounts)) is None


def test_uneven_sums_are_not_a_sale():
    """Биржа собирает депозиты на свой кошелёк: суммы — какие у кого были."""
    assert terms_of(sol(0.7123, 1.88121, 0.40013, 2, 0.5), 5) is None
    assert terms_of(sol(*[1.4985] * 38), 38) is None                    # ферма сгоняет остатки: сумма одна, но не цена


def test_most_of_the_income_must_fit():
    """Приток считается весь: покупки на бирже и выводы — тоже деньги, но не оплата."""
    assert terms_of(sol(*[1] * 8), 10) is not None
    assert terms_of(sol(*[1] * 8), 11) is None
    assert terms_of([], 0) is None


def test_price_wins_over_round_sums():
    """25, 50 и 100 USDC — это и круглые суммы, и одна цена: цена говорит больше."""
    assert terms_of([25_000_000] * 5 + [50_000_000] * 4 + [100_000_000] * 3, 12).unit == 25_000_000


def test_common_sums_come_first():
    terms = terms_of(sol(2, 2, 2, 0.5, 0.5, 0.34, 0.27, 11, 0.13, 0.7), 10)
    assert terms.unit is None and terms.common[:2] == ((2_000_000_000, 3), (500_000_000, 2))


def test_payment_is_hashable():
    """Платежи лежат в окне детектора и сравниваются целиком."""
    one = Payment("a", "a", "b", SOL, 1)
    assert len({one, Payment("a", "a", "b", SOL, 1)}) == 1

"""Платёж на Solana: кошелёк просто отправил деньги на адрес и ничего больше в транзакции не сделал.

Так идут предпродажи (BOME и SLERF, март 2024) и продажи через x402 (FIGHT Pass, 11.11.2025: 3 002 платежа по 50 USDC за
три часа). Обмен и минт тоже переводят деньги, но в них есть чужая программа, а у рассылки много получателей. Что
значит «одна цена», решает правило EVM-монитора (monitor/detectors/identical_deposits.py).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Mapping, Sequence

from monitor.detectors.identical_deposits import best_price, significant_digits
from monitor.store.events import DepositAmount
from solmon.base58 import b58decode, b58encode
from solmon.fees import TIP_ACCOUNTS
from solmon.inscribe import MEMO_PROGRAMS
from solmon.parse import SYSTEM, Instruction, Tx

SOL, USDC, USDT = "SOL", "USDC", "USDT"
STABLES = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": USDC, "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": USDT}
DECIMALS = {SOL: 9, USDC: 6, USDT: 6}
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
COMPUTE_BUDGET = "ComputeBudget111111111111111111111111111111"
TOKEN_ACCOUNTS = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
LIGHTHOUSE = "L2TExMFKdjpN9kozasaurPirfHy9P8sbXoAN1qA3S95"
# Что бывает рядом с простым переводом: лимит и цена вычислений, счёт токена получателя, пометка, проверки кошелька
# Phantom (Lighthouse). Транзакции версии 1 обходятся и без первого
PLAIN = MEMO_PROGRAMS | {SYSTEM, TOKEN, TOKEN_ACCOUNTS, COMPUTE_BUDGET, LIGHTHOUSE}
CLOSE_ACCOUNT = b58encode(b"\x09")       # данные вызова: закрыть счёт токена
MAX_LEGS = 3                            # платёж, доля сервиса и что-то ещё; больше — это рассылка
SHARE = 0.8                             # такая доля притока должна быть оплатой, как на EVM
MAX_MULTIPLE = 10                       # штук за раз, как на EVM
PRICE_DIGITS = 4                        # цену назначает продавец: 49.99
# А сумму без цены — сам плательщик: 0.05, 2.5, 12. Три цифры — это уже 9.97. Круглых у BOME 82%, и с долей 0.8 каждая
# третья выборка из 20 платежей не прошла бы, а с 0.7 — каждая двадцатая
ROUND_DIGITS, ROUND_SHARE = 2, 0.7
CANDIDATES = 20


@dataclass(frozen=True)
class Payment:
    account: str                        # чья история — это история платежей: у стейблов счёт токена, а не кошелёк
    recipient: str
    sender: str
    token: str
    amount: int                         # в мельчайших единицах
    sponsored: bool = False             # комиссию заплатил не отправитель
    x402: bool = False                  # и при этом транзакция собрана так, как требует x402


@dataclass(frozen=True)
class Terms:
    """Почём платят. unit — цена за штуку; None — цены нет, каждый шлёт сколько хочет."""

    unit: int | None
    multiples: tuple[tuple[int, int], ...] = ()         # (штук за раз, платежей) по возрастанию
    common: tuple[tuple[int, int], ...] = ()            # (сумма, платежей), частые первыми
    low: int = 0
    high: int = 0


def floor_of(min_sol: float, min_usd: float) -> dict[str, int]:
    return {token: round((min_sol if token == SOL else min_usd) * 10 ** digits) for token, digits in DECIMALS.items()}


def payment_in(tx: Tx, floor: Mapping[str, int]) -> Payment | None:
    """Платёж, если транзакцию отправили только ради него. floor — самая мелкая сумма каждой монеты, которая считается
    деньгами: пыль рассылают тысячами."""
    if not tx.ok or not tx.direct <= PLAIN:
        return None
    moved = (_transfer(tx, ins) for ins in tx.instructions if ins.parent is None)
    legs = [leg for leg in moved if leg is not None and leg.amount >= floor[leg.token]
            and leg.recipient != leg.sender and leg.recipient not in TIP_ACCOUNTS]
    return max(legs, key=lambda leg: leg.amount) if 0 < len(legs) <= MAX_LEGS else None


def _transfer(tx: Tx, ins: Instruction) -> Payment | None:
    if ins.program not in (SYSTEM, TOKEN):
        return None
    try:
        data = b58decode(ins.data)
    except ValueError:
        return None
    accounts = ins.accounts
    if ins.program == SYSTEM:
        if len(data) != 12 or data[:4] != b"\2\0\0\0" or len(accounts) < 2:
            return None
        sender, target = accounts[:2]
        return Payment(target, target, sender, SOL, int.from_bytes(data[4:], "little"), tx.payer != sender)
    if data[:1] == b"\3" and len(data) == 9 and len(accounts) >= 3:             # Transfer
        source, target, sender = accounts[:3]
        checked = False
    elif data[:1] == b"\x0c" and len(data) == 10 and len(accounts) >= 4:        # TransferChecked
        source, _, target, sender = accounts[:4]
        checked = True
    else:
        return None
    held = tx.tokens.get(target)
    if held is None or held.mint not in STABLES or _closes(tx, source):
        return None
    sponsored = tx.payer != sender
    return Payment(target, held.owner, sender, STABLES[held.mint], int.from_bytes(data[1:9], "little"), sponsored,
                   x402=sponsored and checked and _in_x402_order(tx, ins))


def _closes(tx: Tx, account: str) -> bool:
    """Перевёл и тут же закрыл счёт — это хозяин собирает деньги с рабочих кошельков. Проверка 23.12.2026: так устроены
    97 из 97 переводов на BPSM7w… и 2wPsp7… и ни один из 151 платежа FIGHT Pass, BOME и SLERF."""
    return any(ins.program == TOKEN and ins.parent is None and ins.data == CLOSE_ACCOUNT
               and ins.accounts[:1] == (account,) for ins in tx.instructions)


def _in_x402_order(tx: Tx, transfer: Instruction) -> bool:
    """Порядок задаёт протокол (specs/schemes/exact/scheme_exact_svm.md): лимит вычислений, их цена, счёт получателя,
    если его ещё нет, и перевод. В транзакциях версии 1 лимит и цена лежат в заголовке. Без этой проверки на x402 похожа
    любая покупка в приложении, которое платит комиссию за своих людей."""
    direct = [ins for ins in tx.instructions if ins.parent is None]
    before = Counter(ins.program for ins in direct[:direct.index(transfer)])
    return (before[COMPUTE_BUDGET] == (0 if tx.version == 1 else 2)
            and before.keys() <= {COMPUTE_BUDGET, TOKEN_ACCOUNTS, LIGHTHOUSE})


def income(tx: Tx, account: str) -> int:
    """На сколько вырос остаток счёта: единицы токена у счёта токена, лампорты у кошелька."""
    held = tx.tokens.get(account)
    if held is not None:
        return held.after - held.before
    return next((after - before for known, before, after in zip(tx.accounts, tx.pre, tx.post) if known == account), 0)


def terms_of(amounts: Sequence[int], total: int) -> Terms | None:
    """None — на продажу не похоже. total — сколько раз на адрес вообще приходили деньги, не только платежами."""
    enough, seen = SHARE * total, Counter(amounts).most_common()
    price = best_price([DepositAmount(hex(amount), times) for amount, times in seen[:CANDIDATES]], MAX_MULTIPLE)
    if price is not None and price.deposits >= enough and significant_digits(price.unit) <= PRICE_DIGITS:
        return Terms(price.unit, multiples=price.multiples)
    even = [(amount, times) for amount, times in seen if significant_digits(amount) <= ROUND_DIGITS]
    if len(even) < 2 or sum(times for _, times in even) < ROUND_SHARE * total:         # одна сумма — это цена, она выше
        return None
    sums = [amount for amount, _ in even]
    return Terms(None, common=tuple(even), low=min(sums), high=max(sums))

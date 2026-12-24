"""Цена за единицу среди сумм платежей: по какому прайсу толпа платит на один адрес."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from monitor.store.events import DepositAmount


UNIT_CANDIDATES = 3     # цена за единицу — одна из стольких самых частых сумм получателя


def format_amount(amount: int, decimals: int) -> str:
    """Целое из данных лога — в человеческий вид: 10000000 при шести знаках это 10."""
    if decimals <= 0:
        return str(amount)
    value = Decimal(amount) / (10 ** decimals)
    return format(value.normalize(), "f")


def significant_digits(amount: int) -> int:
    """Значащих цифр в сумме: 1 USDC (1000000) — одна, 0.00098769 ETH — пять. От decimals токена не зависит."""
    return len(str(amount).rstrip("0"))


@dataclass(frozen=True)
class Price:
    """Цена за единицу и её кратные среди частых сумм получателя."""
    unit: int
    multiples: tuple[tuple[int, int], ...]      # (во сколько раз больше цены, депозитов) по возрастанию кратности
    amounts: tuple[str, ...]                    # суммы группы как в базе: по ним группа добирается целиком

    @property
    def deposits(self) -> int:
        return sum(n for _, n in self.multiples)


def best_price(amounts: Sequence[DepositAmount], max_multiple: int) -> Price | None:
    """Цена, под которую подходит больше всего депозитов. Ценой пробуется каждая из самых частых сумм: чаще всего
    берут одну штуку, но не всегда — на SeaDrop 0.02 ETH платили 253 раза, 0.01 ETH — 81, и цена там 0.01."""
    values = [(int(a.amount_hex, 16), a) for a in amounts]
    best: Price | None = None
    for unit, _ in values[:UNIT_CANDIDATES]:
        if unit <= 0:
            continue
        members = sorted(((value // unit, a) for value, a in values
                          if value % unit == 0 and value // unit <= max_multiple), key=lambda m: m[0])
        price = Price(unit=unit, multiples=tuple((k, a.deposits) for k, a in members),
                      amounts=tuple(a.amount_hex for _, a in members))
        if best is None or price.deposits > best.deposits:
            best = price
    return best




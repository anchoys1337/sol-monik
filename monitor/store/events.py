from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DepositAmount:
    amount_hex: str        # сумма как в базе: data лога Transfer или value транзакции
    deposits: int          # сколько депозитов (транзакций) принесли ровно её




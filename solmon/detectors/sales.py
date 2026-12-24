"""Кому платят разные кошельки — по выборке блоков.

Читается каждый N-й блок, поэтому два платежа за час на один адрес — это на деле десятки. За 11 часов 21–22.12.2026
двух разных отправителей с ровными суммами набрали 164 адреса, и почти всем платили редко или круглые сутки: отличить
их можно только по истории адреса, это делает проверка (solmon/inspector.py). Здесь отсеивается то, что видно и так:
один кошелёк, неровные суммы биржи и хозяин фермы, который собрал свои деньги в одном блоке.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from monitor.alerts.pipeline import SuppressAlert
from solmon.payments import Payment, terms_of


class TooEarly(SuppressAlert):
    """Повод верный, но платежей пока мало: пересчитать через again_sec."""

    def __init__(self, reason: str, again_sec: int):
        super().__init__(reason)
        self.again_sec = again_sec


@dataclass(frozen=True)
class Sale:
    account: str                        # чью историю смотреть
    recipient: str
    token: str
    payments: int                       # в выборке за окно


class Sales:
    def __init__(self, *, window_sec: int, min_payers: int):
        self._window, self._min = window_sec, min_payers
        self._paid: dict[str, deque[tuple[int, Payment]]] = {}

    @property
    def tracked(self) -> int:
        return len(self._paid)

    def observe(self, ts: int, payment: Payment) -> None:
        self._paid.setdefault(payment.account, deque()).append((ts, payment))

    def suspects(self, now: int) -> list[Sale]:
        """Кого проверить: min_payers разных кошельков, и не разом, а в стольких же разных блоках."""
        self._forget(now)
        return [Sale(account=account, recipient=paid[-1][1].recipient, token=paid[-1][1].token, payments=len(paid))
                for account, paid in self._paid.items() if len(paid) >= self._min and self._is_crowd(paid)]

    def _is_crowd(self, paid: deque[tuple[int, Payment]]) -> bool:
        return (len({payment.sender for _, payment in paid}) >= self._min and len({ts for ts, _ in paid}) >= self._min
                and terms_of([payment.amount for _, payment in paid], len(paid)) is not None)

    def _forget(self, now: int) -> None:
        for account in list(self._paid):
            paid = self._paid[account]
            while paid and paid[0][0] <= now - self._window:
                paid.popleft()
            if not paid:
                del self._paid[account]

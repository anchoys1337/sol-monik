"""Доплата за скорость — то, что на Solana заменяет цену газа.

Базовая комиссия у всех одна: 5000 лампортов за подпись. Кто торопится, добавляет приоритетную комиссию или чаевые
Jito — перевод на один из восьми его счетов (адреса сверены с docs.jito.wtf 23.12.2026). Приоритетную комиссию берут и с
неудачной транзакции, поэтому опоздавшие на минт тоже участвуют в драке.
"""

from __future__ import annotations

from solmon.parse import Tx

BASE_FEE = 5000
TIP_ACCOUNTS = frozenset({
    "96gYZGLnJYVFmbjzopPSU6QiEV5fGqZNyN9nmNhvrZU5", "HFqU5x63VTqvQss8hp11i4wVV8bD44PvwucfZ2bU7gRe",
    "Cw8CFyM9FkoMi7K7Crf6HNQqf4uEMzpKw6QNghXLvLkY", "ADaUMid9yfUytqMBgopwjb2DTLSokTSzL1zt6iGPaS49",
    "DfXygSm4jCyNCybVYYK6DwvWqjKee8pbDmJGcLWNDXjh", "ADuUkR4vqLUMWXxW9gh6D6L8pMSawimctcNZ5pGwDcEt",
    "DttWaMuVvTiduZRnguLF7jNxTgiMBZ1hyAumKUiL2KRL", "3AVi9Tg9Uo68tJfuvoKvqKNWKkC5wPdSSdeBnizKZ6jT",
})


def extra_fee(tx: Tx) -> int:
    """Лампортов сверх обязательного: приоритетная комиссия и чаевые."""
    priority = max(0, tx.fee - BASE_FEE * len(tx.signers))
    tips = sum(max(0, after - before) for account, before, after in zip(tx.accounts, tx.pre, tx.post)
               if account in TIP_ACCOUNTS)
    return priority + tips

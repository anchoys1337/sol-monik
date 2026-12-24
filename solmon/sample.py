"""Выборка транзакций: прочитать все дорого, а о толпе и цене говорят и пятнадцать."""

from __future__ import annotations

import asyncio
from typing import Sequence

from solmon.parse import Tx, parse_tx
from solmon.rpc import RpcFailed, Signature, SolanaRpc


async def read_sample(rpc: SolanaRpc, rows: Sequence[Signature], limit: int) -> list[Tx]:
    """До limit транзакций, взятых равномерно: подряд идущие бывают от одного человека. Не прочлась ни одна — это
    отказ узла, а не пустая выборка."""
    step = max(1, len(rows) / limit)
    chosen = [rows[int(i * step)] for i in range(min(limit, len(rows)))]
    answers = await asyncio.gather(*(rpc.transaction(row.signature) for row in chosen), return_exceptions=True)
    if chosen and not any(isinstance(answer, dict) for answer in answers):      # null — узел ещё не видел этих подписей
        failed = next((answer for answer in answers if answer is not None), None)
        raise failed if isinstance(failed, RpcFailed) else RpcFailed(
            "getTransaction", type(failed).__name__ if failed is not None else "узел не знает этих подписей")
    parsed = (parse_tx(raw, row.slot, row.ts) for row, raw in zip(chosen, answers) if isinstance(raw, dict))
    return [tx for tx in parsed if tx is not None]

"""Кто стоит за транзакциями программы: толпа людей или один бот.

Обычно человек платит за себя, и люди — это разные плательщики. Но минт бывает через сервер проекта: все 21 000 минтов
AIRC-20 подписал один кошелёк. Получателя выдаёт место в инструкции: счёт сервера и счёт настроек на своих местах
всегда одни и те же, а счёт получателя, в который программа пишет, от минта к минту другой (22.12.2026: 51 разный из 60
минтов). Правило действует, лишь когда вызов называется минтом или раздачей: обходить чужие счета умеет и любой бот.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Iterable

from solmon.base58 import b58decode
from solmon.parse import Tx

_RELAY = re.compile(r"(?i)mint|inscri|claim|airdrop")
RELAY_PAYERS = 2                        # сервер платит с одного-двух кошельков

Place = tuple[bytes, int]               # вид вызова (первые 8 байт данных) и место счёта в нём


@dataclass(frozen=True)
class Crowd:
    txs: int = 0                        # успешных транзакций программы в выборке
    people: int = 0
    payers: int = 0
    relayed: bool = False               # платит сервер проекта, а people — разные счета получателей
    names: Counter[str] = field(default_factory=Counter)


@dataclass(frozen=True)
class Trace:
    """След одной транзакции программы: кто заплатил и в какие счета на каких местах писал минт."""

    payer: str
    written: frozenset[tuple[Place, str]] = frozenset()


def trace(tx: Tx, program: str) -> Trace:
    if not any(_RELAY.search(name) for name in tx.instruction_names(program)):
        return Trace(tx.payer)
    return Trace(tx.payer, frozenset(
        ((_kind(ins.data), place), account)
        for ins in tx.instructions if ins.program == program
        for place, account in enumerate(ins.accounts) if account in tx.writable and account not in tx.signers))


def _kind(data: str) -> bytes:
    try:
        return b58decode(data)[:8]
    except ValueError:
        return b""


def people_of(traces: Iterable[Trace]) -> tuple[int, int]:
    """(разных плательщиков, разных счетов на самом переменчивом месте)."""
    payers, places = set(), defaultdict(set)
    for one in traces:
        payers.add(one.payer)
        for place, account in one.written:
            places[place].add(account)
    return len(payers), max((len(accounts) for accounts in places.values()), default=0)


def crowd_of(txs: Iterable[Tx], program: str) -> Crowd:
    traces, names = [], Counter()
    for tx in txs:
        if tx.ok and program in tx.programs:
            traces.append(trace(tx, program))
            names.update(tx.instruction_names(program))
    payers, recipients = people_of(traces)
    relayed = 0 < payers <= RELAY_PAYERS < recipients
    return Crowd(txs=len(traces), people=recipients if relayed else payers, payers=payers, relayed=relayed, names=names)

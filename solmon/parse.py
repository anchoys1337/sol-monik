"""Транзакция Solana из getBlock / getTransaction (encoding=json) → то, что нужно детекторам.

Кто заплатил, какие программы вызваны на деле (а не перечислены среди счетов), что каждая написала в лог, какие счета
завели и сколько плательщик отдал сверх комиссии и аренды. Битая транзакция — None: одна чужая странность не должна
ронять разбор блока.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, Iterable, Iterator, Mapping, NamedTuple

from solmon.base58 import b58decode, b58encode, is_wallet

SYSTEM = "1" * 32
LOG_PREFIX = "Program log: "
INSTRUCTION_PREFIX = "Instruction: "            # так Anchor подписывает каждый вызов
_INVOKE = re.compile(r"^Program ([1-9A-HJ-NP-Za-km-z]{32,44}) invoke \[(\d+)\]$")
_EXIT = re.compile(r"^Program ([1-9A-HJ-NP-Za-km-z]{32,44}) (?:success|failed)")


@dataclass(frozen=True)
class Instruction:
    program: str
    accounts: tuple[str, ...]
    data: str                       # base58
    parent: str | None = None       # программа верхнего уровня, из которой вызвали; None — вызвана прямо


class Held(NamedTuple):
    """Счёт токена до и после транзакции."""

    owner: str
    mint: str
    before: int
    after: int


@dataclass(frozen=True)
class Tx:
    signature: str
    slot: int
    ts: int
    ok: bool
    fee: int
    signers: tuple[str, ...]
    accounts: tuple[str, ...]       # с адресами из таблиц (lookup tables), по порядку индексов
    instructions: tuple[Instruction, ...]
    logs: tuple[str, ...]
    pre: tuple[int, ...]
    post: tuple[int, ...]
    writable: frozenset[str] = frozenset()      # счета, в которые транзакция может писать
    tokens: Mapping[str, Held] = field(default_factory=dict)        # счета токенов, которых она коснулась
    version: int | str | None = None            # "legacy", 0 или 1

    @property
    def payer(self) -> str:
        return self.accounts[0]

    @cached_property
    def programs(self) -> frozenset[str]:
        return frozenset(i.program for i in self.instructions)

    @cached_property
    def direct(self) -> frozenset[str]:
        """Программы, которые отправитель позвал сам, а не через другую программу."""
        return frozenset(i.program for i in self.instructions if i.parent is None)

    def instruction_names(self, program: str) -> tuple[str, ...]:
        """Имена вызовов программы, как их пишет Anchor, без повторов."""
        names = (line.removeprefix(INSTRUCTION_PREFIX) for owner, line in log_lines(self.logs)
                 if owner == program and line.startswith(INSTRUCTION_PREFIX))
        return tuple(dict.fromkeys(names))

    @cached_property
    def created(self) -> tuple[tuple[str, str], ...]:
        """Счета, которые транзакция завела: (адрес, программа-владелец)."""
        found: dict[str, str] = {}
        for ins in self.instructions:
            if ins.program != SYSTEM:
                continue
            account = _new_account(ins)
            if account is not None:
                found[account[0]] = account[1]
        return tuple(found.items())

    @cached_property
    def paid_tokens(self) -> bool:
        """У плательщика убыло каких-то токенов: цена не только в SOL."""
        change: dict[str, int] = {}
        for held in self.tokens.values():
            if held.owner == self.payer:
                change[held.mint] = change.get(held.mint, 0) + held.after - held.before
        return any(value < 0 for value in change.values())

    @cached_property
    def payer_spend(self) -> int:
        """Сколько лампортов плательщик отдал другим: без комиссии и без аренды счетов, заведённых тут же.

        Счёт с нуля лампортов, который не кошелёк, — тоже аренда: программы заводят свои счета и переводом."""
        if not self.pre or not self.post:
            return 0
        fresh = {address for address, _ in self.created}
        rent = sum(after for address, before, after in zip(self.accounts, self.pre, self.post)
                   if before == 0 and after and (address in fresh or not is_wallet(address)))
        return max(0, self.pre[0] - self.post[0] - self.fee - rent)


def _new_account(ins: Instruction) -> tuple[str, str] | None:
    """createAccount (0), assign (1) и createAccountWithSeed (3) системной программы: владелец — последние 32 байта."""
    try:
        data = b58decode(ins.data)
    except ValueError:
        return None
    kind = int.from_bytes(data[:4], "little") if len(data) >= 36 else -1
    position = {0: 1, 1: 0, 3: 1}.get(kind)
    if position is None or len(ins.accounts) <= position:
        return None
    return ins.accounts[position], b58encode(data[-32:])


def log_lines(logs: Iterable[str]) -> Iterator[tuple[str, str]]:
    """(программа, текст) для каждой строки «Program log:». Чья строка, говорит стек вызовов в самом логе."""
    stack: list[str] = []
    for line in logs:
        call = _INVOKE.match(line)
        if call:
            stack = [*stack[:int(call[2]) - 1], call[1]]
        elif _EXIT.match(line):
            stack = stack[:-1]
        elif stack and line.startswith(LOG_PREFIX):
            yield stack[-1], line.removeprefix(LOG_PREFIX)


def parse_tx(raw: dict[str, Any], slot: int, ts: int) -> Tx | None:
    try:
        message, meta = raw["transaction"]["message"], raw["meta"]
        loaded = meta.get("loadedAddresses") or {}
        accounts = (*message["accountKeys"], *loaded.get("writable", ()), *loaded.get("readonly", ()))
        top = message["instructions"]
        found: list[Instruction] = []
        inner = {group["index"]: group["instructions"] for group in meta.get("innerInstructions") or ()}
        for index, ins in enumerate(top):
            outer = _instruction(ins, accounts, None)
            found.append(outer)
            found.extend(_instruction(child, accounts, outer.program) for child in inner.get(index, ()))
        header, static = message["header"], len(message["accountKeys"])
        signed = int(header["numRequiredSignatures"])
        writable = (*accounts[:signed - int(header.get("numReadonlySignedAccounts") or 0)], *loaded.get("writable", ()),
                    *accounts[signed:static - int(header.get("numReadonlyUnsignedAccounts") or 0)])
        return Tx(signature=raw["transaction"]["signatures"][0], slot=slot, ts=ts, ok=meta["err"] is None,
                  fee=int(meta.get("fee") or 0), signers=tuple(accounts[:signed]), accounts=accounts,
                  instructions=tuple(found), logs=tuple(meta.get("logMessages") or ()),
                  pre=tuple(meta.get("preBalances") or ()), post=tuple(meta.get("postBalances") or ()),
                  writable=frozenset(writable), tokens=_tokens(meta, accounts), version=raw.get("version"))
    except (KeyError, IndexError, TypeError, AttributeError, ValueError):
        return None


def _tokens(meta: dict[str, Any], accounts: tuple[str, ...]) -> dict[str, Held]:
    found: dict[str, Held] = {}
    for row in meta.get("preTokenBalances") or ():
        found[accounts[row["accountIndex"]]] = Held(row.get("owner") or "", row["mint"],
                                                    int(row["uiTokenAmount"]["amount"]), 0)
    for row in meta.get("postTokenBalances") or ():
        address = accounts[row["accountIndex"]]
        was = found[address].before if address in found else 0
        found[address] = Held(row.get("owner") or "", row["mint"], was, int(row["uiTokenAmount"]["amount"]))
    return found


def _instruction(raw: dict[str, Any], accounts: tuple[str, ...], parent: str | None) -> Instruction:
    return Instruction(program=accounts[raw["programIdIndex"]], accounts=tuple(accounts[i] for i in raw["accounts"]),
                       data=raw["data"], parent=parent)

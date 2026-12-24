"""Инскрипции Solana: JSON {"p","op","tick"} в логе программы (AIRC-20) или в мемо (SPL-20 и подобные).

Замер 22.12.2026: в 239 блоках за сутки, 92 тысячи транзакций, такой текст встретился только у AIRC-20, пять раз. Фона
у признака нет, поэтому ему хватает малых порогов. Разбор самого JSON — общий с EVM-монитором (monitor/inscriptions.py):
там же чистится тикер, который пишет кто угодно.
"""

from __future__ import annotations

import itertools
import json
import re
from dataclasses import dataclass
from typing import Iterator

from monitor.inscriptions import Inscription, parse_inscription
from solmon.base58 import b58decode, is_address
from solmon.parse import Tx, log_lines

MEMO_PROGRAMS = frozenset({                 # версии 1, 2 и 4: github.com/solana-program/memo
    "Memo1UhkJRfHyvLMcVucJwxXeuD728EqVDDwQDxFMNo", "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr",
    "Memo4c2pN8afCj432Lb7RMVKi9PbQnnW7ewFFaV3oAH",
})
_NUMBER = re.compile(r"#(\d{1,12})\b")
_TO = re.compile(r"\bto\s+([1-9A-HJ-NP-Za-km-z]{32,44})\b")
_DECODER = json.JSONDecoder()


@dataclass(frozen=True)
class Found:
    program: str                    # чей это лог; у мемо — сама мемо-программа
    inscription: Inscription
    recipient: str                  # кому заминчено: адрес из текста минта, иначе плательщик
    number: int | None = None       # «#5011» перед JSON: сквозной номер минта, если программа его пишет

    @property
    def key(self) -> str:
        """Чья это волна. Тикер защитить нечем: 22.12.2026 чужая программа с текстом AIRC-20 появилась через шесть часов
        после конца минта оригинала. Мемо-программа общая для всех, там волну различает только тикер."""
        return self.inscription.key if self.program in MEMO_PROGRAMS else f"{self.inscription.key}:{self.program}"


def find_inscriptions(tx: Tx) -> list[Found]:
    if not tx.ok:
        return []
    found = []
    logged = ((program, line) for program, line in log_lines(tx.logs) if program not in MEMO_PROGRAMS)
    for program, text in itertools.chain(logged, memos(tx)):
        if '"' not in text or "tick" not in text:           # дешёвый отсев: json на каждую строку лога дорог
            continue
        start = text.find("{")
        if start < 0:
            continue
        try:
            body, end = _DECODER.raw_decode(text, start)
        except (ValueError, RecursionError):
            continue
        ins = parse_inscription(f"data:,{text[start:end]}")
        if ins is None:
            continue
        after, number = _TO.search(text, end), _NUMBER.search(text, 0, start)
        named = (after[1] if after else None, body.get("to"))           # AIRC-20 пишет адрес после JSON, sais-20 — в нём
        to = next(filter(is_address, named), tx.payer)
        found.append(Found(program=program, inscription=ins, recipient=to, number=int(number[1]) if number else None))
    return found


def memos(tx: Tx) -> Iterator[tuple[str, str]]:
    """Программа и текст каждого мемо. Берётся из данных вызова: версии 1 и 2 повторяют текст в логе, а четвёртая пишет
    туда только длину."""
    for ins in tx.instructions:
        if ins.program not in MEMO_PROGRAMS:
            continue
        try:
            text = b58decode(ins.data).decode()
        except ValueError:
            continue
        if text:
            yield ins.program, text

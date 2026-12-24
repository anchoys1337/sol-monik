"""Инскрипции в транзакции: JSON {"p","op","tick"} в логе программы или в мемо."""

from __future__ import annotations

import dataclasses
import json

import pytest

from solmon.base58 import b58encode
from solmon.inscribe import MEMO_PROGRAMS, find_inscriptions, memos
from solmon.parse import Instruction, parse_tx

AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"
MEMO = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"
MEMO_V4 = "Memo4c2pN8afCj432Lb7RMVKi9PbQnnW7ewFFaV3oAH"


@pytest.fixture
def airc(raw_txs):
    raw = raw_txs["airc_mint"]
    return parse_tx(raw["tx"], raw["slot"], raw["blockTime"])


def with_log(tx, program, text):
    return dataclasses.replace(tx, logs=(f"Program {program} invoke [1]", f"Program log: {text}",
                                         f"Program {program} success"))


def with_memo(tx, program, text):
    """Мемо-программы версий 1 и 2 повторяют текст в логе, четвёртая пишет только длину."""
    said = f"Memo (len {len(text)})" + (": " + json.dumps(text) if program != MEMO_V4 else "")
    return dataclasses.replace(with_log(tx, program, said),
                               instructions=(Instruction(program, (), b58encode(text.encode())),))


def test_airc20_mint_is_read_from_the_program_log(airc):
    [found] = find_inscriptions(airc)
    assert (found.program, found.recipient, found.number) == (AIRC, "JeDN3AjUCnJUUDbTEmg1LKnSyKjCdZPCimPSoE4SpLD", 5011)
    ins = found.inscription
    assert (ins.protocol, ins.op, ins.tick, ins.amt) == ("airc-20", "mint", "airc", "1000")


@pytest.mark.parametrize("program", sorted(MEMO_PROGRAMS))
def test_memo_inscription_belongs_to_the_payer(airc, program):
    """Получателя мемо не называет: минтит тот, кто платит. Текст есть и в логе, и в данных вызова — минт один."""
    [found] = find_inscriptions(with_memo(airc, program, '{"p":"spl-20","op":"mint","tick":"GHOST","amt":"1"}'))
    assert found.program == program and found.recipient == airc.payer
    assert found.inscription.key == found.key == "spl-20:ghost"


def test_recipient_named_in_the_text_is_the_minter(airc):
    """sais-20, 23.12.2026: один человек платит за минт на много кошельков. Счёт плательщиков отстал от счёта получателей
    на час: 50 за час набралось в 11:30, а карточка ушла в 12:25."""
    said = ('{"p":"sais-20","op":"mint","tick":"sais","amt":"1000","n":1,"to":"8aSonscqVctXNaqqdLTxwFEsaw4mBAStVi68DsKgaXNj",'
            '"c":"882a395e3852c9ddd9f6389fa5371aed","exp":1798011049}')
    [found] = find_inscriptions(with_memo(airc, MEMO, said))
    assert found.recipient == "8aSonscqVctXNaqqdLTxwFEsaw4mBAStVi68DsKgaXNj" != airc.payer
    assert found.key == "sais-20:sais"


@pytest.mark.parametrize("to", ['"кому-то"', "7", "null", "[]", '"0OIl"', '{"a":1}'])
def test_strange_recipient_leaves_the_payer(airc, to):
    [found] = find_inscriptions(with_memo(airc, MEMO, f'{{"p":"x-20","op":"mint","tick":"a","to":{to}}}'))
    assert found.recipient == airc.payer


def test_data_uri_in_a_memo_is_read_too(airc):
    memo = 'data:,{"p":"spl-20","op":"deploy","tick":"sols","max":"21000000"}'
    [found] = find_inscriptions(with_memo(airc, MEMO, memo))
    assert (found.inscription.op, found.inscription.max) == ("deploy", "21000000")


def test_memo_v4_keeps_its_text_out_of_the_log(raw_txs):
    """Мемо v4 (solana-program/memo 4.0) пишет в лог только «Memo (len 34)»."""
    raw = raw_txs["memo_v4"]
    tx = parse_tx(raw["tx"], raw["slot"], raw["blockTime"])
    assert "Program log: Memo (len 34)" in tx.logs
    assert list(memos(tx)) == [(MEMO_V4, '{"intentId":"675aa8a-7b42227-bff"}')]


def test_memo_that_is_not_text_is_skipped(airc):
    broken = dataclasses.replace(airc, instructions=(Instruction(MEMO, (), b58encode(b"\xff\xfe{")),
                                                     Instruction(MEMO, (), "0OIl"), Instruction(MEMO, (), "")))
    assert list(memos(broken)) == []


def test_other_json_is_not_an_inscription(raw_txs):
    raw = raw_txs["memo_json"]
    assert find_inscriptions(parse_tx(raw["tx"], raw["slot"], raw["blockTime"])) == []


@pytest.mark.parametrize("text", [
    '{"p":"x-20","op":"mint"}',                         # без тикера
    '{"p":"x-20","op":"mint","tick":"a"',               # обрезано
    '{"p":1,"op":"mint","tick":"a"}', '{{{{"p"', '"p" "op" "tick"', "{" * 3000 + '"op"',
])
def test_broken_or_foreign_text_gives_nothing(airc, text):
    assert find_inscriptions(with_log(airc, AIRC, text)) == []


def test_failed_transaction_mints_nothing(airc):
    assert find_inscriptions(dataclasses.replace(airc, ok=False)) == []


def test_several_mints_in_one_transaction_are_all_counted(airc):
    logs = [f"Program {AIRC} invoke [1]"]
    for i, who in enumerate((airc.payer, "Drz8tGuPtgKUAmctZQXa9DiqbYHcVfUweerHCC5Bh8AZ")):
        logs.append(f'Program log: airc-20 #{i} {{"p":"airc-20","op":"mint","tick":"airc","amt":"1000"}} to {who}')
    found = find_inscriptions(dataclasses.replace(airc, logs=tuple(logs)))
    assert [f.recipient for f in found] == [airc.payer, "Drz8tGuPtgKUAmctZQXa9DiqbYHcVfUweerHCC5Bh8AZ"]

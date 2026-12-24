"""Люди или один бот: сколько разных участников стоит за транзакциями программы."""

from __future__ import annotations

import dataclasses

import pytest

from solmon.base58 import b58encode
from solmon.crowd import crowd_of, people_of, trace
from solmon.parse import parse_tx

AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"


def address(i: int) -> str:
    return b58encode(bytes([7]) * 31 + bytes([i]))


@pytest.fixture
def opened(raw_txs):
    raw = raw_txs["airc_open_holder"]
    return parse_tx(raw["tx"], raw["slot"], raw["blockTime"])


def paid_by(tx, payer):
    return dataclasses.replace(tx, accounts=(payer, *tx.accounts[1:]), signers=(payer,))


def holder(tx, account):
    """Та же транзакция, но получатель другой: его счёт holder — второй в списке."""
    def moved(items):
        return tuple(account if item == tx.accounts[1] else item for item in items)

    return dataclasses.replace(tx, accounts=moved(tx.accounts), writable=frozenset(moved(tx.writable)), instructions=tuple(
        dataclasses.replace(i, accounts=moved(i.accounts)) for i in tx.instructions))


def renamed(tx, name):
    return dataclasses.replace(tx, logs=tuple(line.replace("Instruction: Mint", f"Instruction: {name}")
                                              .replace("Instruction: OpenHolder", f"Instruction: {name}")
                                              for line in tx.logs))


def test_each_payer_is_a_person(opened):
    crowd = crowd_of([paid_by(opened, address(i % 3)) for i in range(6)], AIRC)
    assert (crowd.txs, crowd.people, crowd.relayed) == (6, 3, False)


def test_mint_through_one_server_is_counted_by_recipients(opened):
    """AIRC-20: все 21 000 минтов подписал один сервер. Людей видно только по счетам holder."""
    crowd = crowd_of([holder(opened, address(i)) for i in range(5)], AIRC)
    assert (crowd.payers, crowd.people, crowd.relayed) == (1, 5, True)


def test_one_bot_making_accounts_is_one_person(opened):
    """Загрузка файлов тоже заводит счета от одного плательщика, но это не толпа: имя вызова не про минт."""
    crowd = crowd_of([renamed(holder(opened, address(i)), "CreateFile") for i in range(5)], AIRC)
    assert (crowd.people, crowd.relayed) == (1, False)


def test_names_are_counted_per_transaction(opened, raw_txs):
    raw = raw_txs["airc_mint"]
    mint = parse_tx(raw["tx"], raw["slot"], raw["blockTime"])
    assert crowd_of([opened, mint, mint], AIRC).names == {"Mint": 3, "OpenHolder": 1}


def test_failed_and_foreign_transactions_do_not_count(opened, raw_txs):
    raw = raw_txs["core_transfer"]
    foreign = parse_tx(raw["tx"], raw["slot"], raw["blockTime"])
    crowd = crowd_of([opened, dataclasses.replace(opened, ok=False), foreign], AIRC)
    assert crowd.txs == 1


def test_empty_sample():
    assert crowd_of([], AIRC).people == 0


def test_repeated_mints_to_old_holders_are_seen_too(raw_txs):
    """Новый счёт программа заводит только новичку. Дальше тот же минт просто пишет в готовый счёт получателя."""
    raw = raw_txs["airc_mint"]
    mint = parse_tx(raw["tx"], raw["slot"], raw["blockTime"])
    old = next(a for i in mint.instructions if i.program == AIRC for a in i.accounts[2:3])

    def to(account):
        def moved(items):
            return tuple(account if item == old else item for item in items)
        return dataclasses.replace(mint, accounts=moved(mint.accounts), writable=frozenset(moved(mint.writable)),
                                   instructions=tuple(dataclasses.replace(i, accounts=moved(i.accounts))
                                                      for i in mint.instructions))

    crowd = crowd_of([to(address(i % 4)) for i in range(12)], AIRC)
    assert mint.created == () and (crowd.payers, crowd.people, crowd.relayed) == (1, 4, True)


def test_accounts_the_program_only_reads_are_not_recipients(opened):
    """Программа читает то один, то другой справочник: минт от этого не становится толпой."""
    def read_only(i):
        tx = holder(opened, address(i))
        return dataclasses.replace(tx, writable=tx.writable - {address(i)})

    crowd = crowd_of([read_only(i) for i in range(5)], AIRC)
    assert (crowd.people, crowd.relayed) == (1, False)


def test_people_are_counted_the_same_way_in_a_handful_of_hits(opened):
    """По двум-трём попаданиям в выборку блоков решают, стоит ли программа запросов."""
    assert people_of([trace(holder(opened, address(i)), AIRC) for i in range(3)]) == (1, 3)
    assert people_of([trace(renamed(holder(opened, address(i)), "Crank"), AIRC) for i in range(3)]) == (1, 0)
    assert people_of([trace(paid_by(opened, address(i)), AIRC) for i in range(3)])[0] == 3
    assert people_of([]) == (0, 0)

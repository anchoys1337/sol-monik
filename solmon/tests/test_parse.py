"""Разбор транзакции: кто платил, какие программы вызваны, что они написали в лог, какие счета завели."""

from __future__ import annotations

import pytest

from solmon.parse import Tx, log_lines, parse_tx

AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"
CORE = "CoREENxT6tW1HoK8ypY1SxRMZTcVPm7R94rH4PZNhX7d"
CORE_GUARD = "CMAGAKJ67e9hRZgfC5SFTbZH8MgEmtqazKXjmkaJjWTJ"
CORE_MACHINE = "CMACYFENjoBMHzapRXyo1JZkVS6EtaDDzkjMrmQLvr4J"


@pytest.fixture
def tx(raw_txs):
    return lambda name: parse_tx(raw_txs[name]["tx"], raw_txs[name]["slot"], raw_txs[name]["blockTime"])


def test_payer_is_first_account_and_signers_follow_the_header(tx):
    mint = tx("airc_mint")
    assert mint.payer == "DtDsHXn7SwaLjtkzoLVMLRyuVLtRC8KYp7j5e5x8w2BV"
    assert mint.signers == (mint.payer,)
    assert len(tx("core_server_mint").signers) == 3


def test_slot_time_and_success(tx, raw_txs):
    mint = tx("airc_mint")
    assert (mint.slot, mint.ts, mint.ok) == (484667404, raw_txs["airc_mint"]["blockTime"], True)
    assert tx("failed").ok is False


def test_programs_include_inner_calls(tx):
    assert {CORE, CORE_GUARD, CORE_MACHINE} <= tx("core_guard_mint").programs


def test_program_named_only_as_an_account_is_not_called(raw_txs):
    """Боты перечисляют чужие программы среди счетов, не вызывая их: это не активность программы."""
    raw = raw_txs["airc_mint"]
    message = raw["tx"]["transaction"]["message"]
    changed = {**raw["tx"], "transaction": {**raw["tx"]["transaction"],
                                            "message": {**message, "accountKeys": [*message["accountKeys"], CORE]}}}
    parsed = parse_tx(changed, 1, 2)
    assert CORE in parsed.accounts
    assert CORE not in parsed.programs


def test_log_lines_name_the_program_that_wrote_them(tx):
    lines = list(log_lines(tx("core_guard_mint").logs))
    assert (CORE_GUARD, "Instruction: MintV1") in lines
    assert (CORE_MACHINE, "Instruction: MintAsset") in lines
    assert (CORE, "Instruction: Create") in lines


def test_log_of_a_program_called_twice_returns_to_the_caller():
    logs = ["Program A1111111111111111111111111111111111111 invoke [1]",
            "Program B1111111111111111111111111111111111111 invoke [2]", "Program log: внутри",
            "Program B1111111111111111111111111111111111111 failed: custom program error: 0x1", "Program log: снаружи",
            "Program A1111111111111111111111111111111111111 success", "Program log: ничьё"]
    assert list(log_lines(logs)) == [("B1111111111111111111111111111111111111", "внутри"),
                                     ("A1111111111111111111111111111111111111", "снаружи")]


def test_instruction_names_belong_to_their_program(tx):
    assert tx("core_guard_mint").instruction_names(CORE_GUARD) == ("MintV1",)
    assert tx("airc_mint").instruction_names(AIRC) == ("Mint",)


def test_instructions_know_who_called_them(tx):
    core = [i for i in tx("core_guard_mint").instructions if i.program == CORE]
    assert [i.parent for i in core] == [CORE_GUARD]
    assert [i.parent for i in tx("core_server_mint").instructions if i.program == CORE] == [None]


def test_created_accounts_are_named_with_their_new_owner(tx):
    """Счёт holder у AIRC-20 заводится на каждого нового получателя: у минта через сервер это единственный след людей."""
    assert tx("airc_open_holder").created == (("DXU2KtkR9zidKGahNyC5n3NWNdhsdjc9YGQSY7MYcA33", AIRC),)
    assert tx("airc_mint").created == ()


def test_payer_spend_excludes_fee_and_rent_of_new_accounts(tx):
    """0.00054 SOL ушли на комиссию и аренду счёта holder: минт бесплатный, и платой это называть нельзя."""
    assert tx("airc_open_holder").payer_spend == 0


def test_payer_spend_counts_the_price():
    """0.5 SOL ушли кошельку автора, 0.002 — на аренду нового счёта, 5 000 — комиссия."""
    raw = {"version": 0, "transaction": {"signatures": ["s"], "message": {
               "header": {"numRequiredSignatures": 1}, "instructions": [],
               "accountKeys": ["DtDsHXn7SwaLjtkzoLVMLRyuVLtRC8KYp7j5e5x8w2BV", AIRC,
                               "DXU2KtkR9zidKGahNyC5n3NWNdhsdjc9YGQSY7MYcA33"]}},
           "meta": {"err": None, "fee": 5000, "preBalances": [10 ** 9, 7, 0],
                    "postBalances": [10 ** 9 - 5000 - 500_000_000 - 2_000_000, 500_000_007, 2_000_000]}}
    assert parse_tx(raw, 1, 2).payer_spend == 500_000_000


def _with_tokens(raw, before, after):
    payer = raw["tx"]["transaction"]["message"]["accountKeys"][0]
    rows = lambda amount: [{"accountIndex": 1, "mint": "USDC", "owner": payer, "uiTokenAmount": {"amount": str(amount)}}]
    return {**raw["tx"], "meta": {**raw["tx"]["meta"], "preTokenBalances": rows(before), "postTokenBalances": rows(after)}}


def test_payment_in_tokens_is_noticed(raw_txs):
    """Минт за USDC: в SOL плательщик не отдал ничего, и без этой проверки он выглядел бы бесплатным."""
    raw = raw_txs["core_guard_mint"]
    assert parse_tx(_with_tokens(raw, 5_000_000, 0), 1, 2).paid_tokens
    assert not parse_tx(_with_tokens(raw, 0, 5_000_000), 1, 2).paid_tokens
    assert not parse_tx(raw["tx"], 1, 2).paid_tokens


def test_transaction_without_logs_is_parsed(raw_txs):
    raw = {**raw_txs["airc_mint"]["tx"], "meta": {**raw_txs["airc_mint"]["tx"]["meta"], "logMessages": None}}
    parsed = parse_tx(raw, 1, 2)
    assert parsed.logs == () and AIRC in parsed.programs


@pytest.mark.parametrize("broken", [{}, {"transaction": {}}, {"transaction": {"message": {}}, "meta": None}])
def test_broken_transaction_is_skipped(broken):
    assert parse_tx(broken, 1, 2) is None


def test_result_is_a_tx(tx):
    assert isinstance(tx("airc_mint"), Tx) and tx("airc_mint").signature.startswith("Z559snJQ")



def test_writable_accounts_come_from_the_header(raw_txs):
    """Проверка по факту: у кого изменился баланс, в те счета точно писали."""
    for name in ("airc_mint", "core_guard_mint", "pump_buy"):
        raw = raw_txs[name]
        tx = parse_tx(raw["tx"], raw["slot"], raw["blockTime"])
        changed = {a for a, before, after in zip(tx.accounts, tx.pre, tx.post) if before != after}
        assert changed <= tx.writable and "1" * 32 not in tx.writable and tx.payer in tx.writable


def test_direct_calls_are_told_from_calls_through_other_programs(raw_txs):
    """Обменник, в который людей ведёт Jupiter, люди не выбирали: важны программы, которые зовут прямо."""
    raw = raw_txs["core_guard_mint"]
    tx = parse_tx(raw["tx"], raw["slot"], raw["blockTime"])
    assert "CoREENxT6tW1HoK8ypY1SxRMZTcVPm7R94rH4PZNhX7d" in tx.programs - tx.direct
    assert tx.direct < tx.programs


@pytest.mark.parametrize("name, version", [("pump_buy", 1), ("pay_usdc_x402", 0), ("pay_sol", "legacy")])
def test_version_is_kept(raw_txs, name, version):
    """В версии 1 лимит и цена вычислений лежат в заголовке, и среди инструкций их искать нельзя."""
    raw = raw_txs[name]
    assert parse_tx(raw["tx"], raw["slot"], raw["blockTime"]).version == version

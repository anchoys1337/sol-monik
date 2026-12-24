"""Клиент RPC: лимиты по методам, запасной узел, пропущенные слоты, секретность адреса."""

from __future__ import annotations

import base64
import struct

import pytest

from monitor.settings import SettingsError
from solmon.base58 import b58decode
from solmon.rpc import RpcFailed, SolanaRpc
from solmon.tests.fakes import FakeClock, HttpStatus, NodeError

AIRC = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf"
AIRC_DATA = "DLRAPZo17mddcDzdZsUtFNa6HAUmobVFFfj2tixzJaWS"


def client(session, *nodes, clock=None, limits=None):
    clock = clock or FakeClock()
    return SolanaRpc(session, [node.url for node in nodes], limits=limits or {}, clock=clock, sleep=clock.sleep)


async def test_result_is_returned(nodes, session):
    node = await nodes()
    node.methods["getSlot"] = lambda *_: 484779923
    assert await client(session, node).call("getSlot") == 484779923


async def test_method_limit_is_spread_over_the_window(nodes, session):
    """Публичный узел даёт 10 getSignaturesForAddress за 10 секунд, лишний запрос вернулся бы отказом 429."""
    node, clock = await nodes(), FakeClock()
    node.methods["getSignaturesForAddress"] = lambda *_: []
    rpc = client(session, node, clock=clock, limits={"getSignaturesForAddress": 2})
    for _ in range(5):
        await rpc.call("getSignaturesForAddress", AIRC)
    assert node.count("getSignaturesForAddress") == 5
    assert 20 <= clock.now - 1000 < 21


async def test_limit_of_one_method_does_not_hold_another(nodes, session):
    node, clock = await nodes(), FakeClock()
    node.methods.update(getBlock=lambda *_: {}, getSlot=lambda *_: 1)
    rpc = client(session, node, clock=clock, limits={"getBlock": 1})
    await rpc.call("getBlock", 1)
    await rpc.call("getSlot")
    assert clock.slept == []


async def test_rate_limited_node_hands_over_to_the_next(nodes, session):
    first, second = await nodes(), await nodes()
    first.methods["getSlot"] = lambda *_: (_ for _ in ()).throw(HttpStatus(429, {"Retry-After": "30"}))
    second.methods["getSlot"] = lambda *_: 7
    rpc = client(session, first, second)
    assert await rpc.call("getSlot") == 7
    assert await rpc.call("getSlot") == 7
    assert first.count("getSlot") == 1          # на паузе по Retry-After: второй раз к нему не ходим


async def test_only_node_is_waited_for_after_429(nodes, session):
    node, clock, answers = await nodes(), FakeClock(), [HttpStatus(429, {"Retry-After": "10"}), 5]

    def reply(*_):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    node.methods["getSlot"] = reply
    assert await client(session, node, clock=clock).call("getSlot") == 5
    assert clock.now - 1000 >= 10


async def test_broken_node_gives_an_error_without_its_address(nodes, session):
    node = await nodes()
    node.methods["getSlot"] = lambda *_: (_ for _ in ()).throw(HttpStatus(500))
    with pytest.raises(RpcFailed) as error:
        await client(session, node).call("getSlot")
    assert "SECRET" not in str(error.value) and "getSlot" in str(error.value)
    assert node.count("getSlot") > 1            # одиночный сбой не повод сдаваться


@pytest.mark.parametrize("code", [-32004, -32005, -32014, -32016, -32019, 429])
async def test_busy_node_is_asked_again(nodes, session, code):
    """−32019: «Failed to query long-term storage; please try again». На нём 23.12.2026 за 11 часов оборвались восемь
    проверок сборов."""
    node, answers = await nodes(), [NodeError(code, "please try again"), 5]
    def reply(*_):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    node.methods["getSlot"] = reply
    assert await client(session, node).call("getSlot") == 5


async def test_node_error_is_not_retried(nodes, session):
    node = await nodes()
    node.methods["getAccountInfo"] = lambda *_: (_ for _ in ()).throw(NodeError(-32602, "Invalid param"))
    with pytest.raises(RpcFailed):
        await client(session, node).call("getAccountInfo", "x")
    assert node.count("getAccountInfo") == 1


@pytest.mark.parametrize("code", [-32007, -32009])
async def test_skipped_slot_is_not_an_error(nodes, session, code):
    node = await nodes()
    node.methods["getBlock"] = lambda *_: (_ for _ in ()).throw(NodeError(code, "Slot 1 was skipped"))
    assert await client(session, node).block(1) is None


async def test_block_is_asked_with_version_one_transactions(nodes, session):
    """С версией 0 узел отвечает ошибкой −32015: в блоках уже есть транзакции версии 1."""
    node = await nodes()
    node.methods["getBlock"] = lambda *_: {"blockTime": 1797946975, "transactions": [1, 2]}
    block = await client(session, node).block(484620576)
    assert (block.slot, block.ts, block.transactions) == (484620576, 1797946975, [1, 2])
    assert node.calls[0][1][1]["maxSupportedTransactionVersion"] == 1


async def test_blocks_are_asked_from_the_end_of_the_list(nodes, session):
    """Блок есть у всех и весит больше всех прочих ответов. Первый узел бережём для того, чего у запасных нет, а
    PublicNode к тому же сжимает лучше: 5.8 ГБ в сутки против 8.9 (замер 23.12.2026)."""
    first, second = await nodes(), await nodes()
    for node in (first, second):
        node.methods.update(getBlock=lambda *_: {"blockTime": 1, "transactions": []}, getSlot=lambda *_: 1)
    rpc = client(session, first, second)
    await rpc.block(1)
    await rpc.slot()
    assert (first.count("getBlock"), second.count("getBlock")) == (0, 1)
    assert (first.count("getSlot"), second.count("getSlot")) == (1, 0)


async def test_block_comes_from_the_first_node_when_the_last_is_down(nodes, session):
    first, second = await nodes(), await nodes()
    first.methods["getBlock"] = lambda *_: {"blockTime": 7, "transactions": []}
    second.methods["getBlock"] = lambda *_: (_ for _ in ()).throw(HttpStatus(500))
    assert (await client(session, first, second).block(1)).ts == 7


async def test_signatures_are_typed_and_pass_the_bounds(nodes, session):
    node = await nodes()
    node.methods["getSignaturesForAddress"] = lambda *_: [
        {"signature": "a", "slot": 5, "blockTime": 100, "err": None, "memo": None},
        {"signature": "b", "slot": 4, "blockTime": 99, "err": {"x": 1}, "memo": "[3] abc"}]
    found = await client(session, node).signatures(AIRC, limit=50, until="z")
    assert [(s.signature, s.slot, s.ts, s.ok) for s in found] == [("a", 5, 100, True), ("b", 4, 99, False)]
    assert node.calls[0][1] == [AIRC, {"limit": 50, "until": "z"}]


async def test_account_slice_is_decoded(nodes, session):
    node = await nodes()
    node.methods["getAccountInfo"] = lambda *_: {"value": {
        "owner": "own", "space": 9, "data": [base64.b64encode(b"abc").decode(), "base64"]}}
    account = await client(session, node).account(AIRC_DATA, offset=0, length=3)
    assert (account.owner, account.space, account.data) == ("own", 9, b"abc")
    assert node.calls[0][1][1]["dataSlice"] == {"offset": 0, "length": 3}


async def test_missing_account_is_none(nodes, session):
    node = await nodes()
    node.methods["getAccountInfo"] = lambda *_: {"value": None}
    assert await client(session, node).account(AIRC_DATA) is None


async def test_several_accounts_come_in_one_request(nodes, session):
    node = await nodes()
    node.methods["getMultipleAccounts"] = lambda *_: {"value": [
        {"owner": "own", "space": 3, "data": [base64.b64encode(b"abc").decode(), "base64"]}, None]}
    first, second = await client(session, node).accounts([AIRC_DATA, AIRC])
    assert (first.owner, first.space, first.data, second) == ("own", 3, b"abc", None)
    assert [params[0] for _, params in node.calls] == [[AIRC_DATA, AIRC]]


async def test_nothing_to_ask_about_is_not_a_request(nodes, session):
    node = await nodes()
    assert await client(session, node).accounts([]) == [] and node.calls == []


async def test_deploys_are_selected_by_the_high_bytes_of_the_slot(nodes, session):
    """Слот деплоя лежит в счёте как u64: старшие байты в фильтре дают окно в 65 536 слотов, около четырёх часов."""
    node, slot = await nodes(), 484232250
    header = struct.pack("<IQB", 3, slot, 1) + b58decode("2PDaqC2gGvK1irqfkm7CG6WmZRiFzT4VWnWjTPKktxS5")
    node.methods["getProgramAccounts"] = lambda *_: [
        {"pubkey": AIRC_DATA, "account": {"data": [base64.b64encode(header).decode(), "base64"], "space": 446981}}]
    [deploy] = await client(session, node).deploys(slot)
    assert (deploy.programdata, deploy.slot, deploy.size) == (AIRC_DATA, slot, 446981)
    filters = node.calls[0][1][1]["filters"]
    assert b58decode(filters[0]["memcmp"]["bytes"]) == b"\x03\0\0\0"
    assert filters[1]["memcmp"]["offset"] == 6
    assert b58decode(filters[1]["memcmp"]["bytes"]) == struct.pack("<Q", slot)[2:]


async def test_program_is_found_by_its_data_account(nodes, session):
    node = await nodes()
    node.methods["getProgramAccounts"] = lambda *_: [{"pubkey": AIRC, "account": {"data": ["", "base64"]}}]
    assert await client(session, node).program_of(AIRC_DATA) == AIRC
    assert {"memcmp": {"offset": 4, "bytes": AIRC_DATA}} in node.calls[0][1][1]["filters"]


async def test_all_programs_come_in_one_request(nodes, session):
    """Первый запуск: у двух тысяч программ искать адрес по одному — полчаса, а весь список — один запрос на 25 МБ."""
    node = await nodes()
    node.methods["getProgramAccounts"] = lambda *_: [
        {"pubkey": AIRC, "account": {"data": [base64.b64encode(b58decode(AIRC_DATA)).decode(), "base64"]}}]
    assert await client(session, node).all_programs() == {AIRC_DATA: AIRC}


async def test_requests_are_counted_by_method(nodes, session):
    node = await nodes()
    node.methods["getSlot"] = lambda *_: 1
    rpc = client(session, node)
    await rpc.call("getSlot")
    await rpc.call("getSlot")
    assert rpc.counts == {"getSlot": 2}


async def test_whole_history_is_asked_only_from_an_archive_node(nodes, session):
    """PublicNode хранит около 30 часов: по его ответу программа, задеплоенная год назад, выглядела бы новой."""
    short, archive = await nodes(), await nodes()
    short.methods.update(getFirstAvailableBlock=lambda: 484282814, getSignaturesForAddress=lambda _a, _c: [])
    old = {"signature": "s", "slot": 5, "blockTime": 1700000000, "err": None}
    archive.methods.update(getFirstAvailableBlock=lambda: 0, getSignaturesForAddress=lambda _a, _c: [old])
    clock = FakeClock()
    rpc = SolanaRpc(session, [short.url, archive.url], clock=clock, sleep=clock.sleep)
    assert [s.ts for s in await rpc.signatures("a", whole=True)] == [1700000000]
    assert await rpc.signatures("a") == []                      # обычный вопрос идёт первому узлу
    await rpc.signatures("a", whole=True)
    assert short.count("getFirstAvailableBlock") == archive.count("getFirstAvailableBlock") == 1


async def test_without_an_archive_node_the_answer_is_a_refusal(nodes, session):
    node = await nodes()
    node.methods.update(getFirstAvailableBlock=lambda: 484282814, getSignaturesForAddress=lambda _a, _c: [])
    clock = FakeClock()
    with pytest.raises(RpcFailed, match="полной историей"):
        await SolanaRpc(session, [node.url], clock=clock, sleep=clock.sleep).signatures("a", whole=True)


MAINNET = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"


async def test_node_of_another_network_is_refused_at_the_start(nodes, session):
    """Ключ от devnet вместо mainnet: монитор работал бы и молчал, и понять почему было бы неоткуда."""
    main, dev = await nodes(), await nodes()
    main.methods["getGenesisHash"], dev.methods["getGenesisHash"] = lambda: MAINNET, lambda: "EtWTRABZaYq6iMfeYKouRu166VU2xqa1"
    await client(session, main).check_network()
    with pytest.raises(SettingsError, match="узел 2"):
        await client(session, main, dev).check_network()


async def test_silent_node_does_not_stop_the_start(nodes, session):
    main, silent = await nodes(), await nodes()
    main.methods["getGenesisHash"] = lambda: MAINNET

    def refuse():
        raise HttpStatus(500)

    silent.methods["getGenesisHash"] = refuse
    await client(session, main, silent).check_network()


async def test_node_that_forbids_a_method_is_not_a_spare_for_it(nodes, session):
    """PublicNode отвечает 403 на getProgramAccounts. Основной узел на паузе после 429 — надо дождаться его, а не
    тратить попытки на отказ."""
    main, spare = await nodes(), await nodes()
    answers = iter([HttpStatus(429, {"Retry-After": "10"}), ["ok"], ["ok"]])

    def programs(*_):
        answer = next(answers)
        if isinstance(answer, HttpStatus):
            raise answer
        return answer

    def forbidden(*_):
        raise HttpStatus(403)

    main.methods["getProgramAccounts"], spare.methods["getProgramAccounts"] = programs, forbidden
    spare.methods["getSlot"] = main.methods["getSlot"] = lambda *_: 5
    clock = FakeClock()
    rpc = client(session, main, spare, clock=clock)
    assert await rpc.call("getProgramAccounts") == ["ok"]
    assert await rpc.call("getProgramAccounts") == ["ok"]
    assert spare.count("getProgramAccounts") == 1                       # второй раз его об этом не спрашивают
    assert await rpc.call("getSlot") == 5


async def test_method_forbidden_everywhere_is_a_failure(nodes, session):
    node = await nodes()

    def forbidden(*_):
        raise HttpStatus(403)

    node.methods["getProgramAccounts"] = forbidden
    clock = FakeClock()
    rpc = client(session, node, clock=clock)
    with pytest.raises(RpcFailed, match="403"):
        await rpc.call("getProgramAccounts")
    with pytest.raises(RpcFailed, match="закрыт на всех узлах"):
        await rpc.call("getProgramAccounts")
    assert node.count("getProgramAccounts") == 1
    clock.now += 3700                                                   # запрет бывает временным: через час — снова
    node.methods["getProgramAccounts"] = lambda *_: ["ok"]
    assert await rpc.call("getProgramAccounts") == ["ok"]


async def test_unknown_method_goes_to_the_next_node(nodes, session):
    first, second = await nodes(), await nodes()

    def missing(*_):
        raise NodeError(-32601, "Method not found")

    first.methods["getSlot"], second.methods["getSlot"] = missing, lambda *_: 7
    assert await client(session, first, second).slot() == 7

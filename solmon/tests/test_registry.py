"""Учёт программ: новые деплои находятся по слоту, байткод читается один раз, обновление отличается от новой."""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import gzip
import sqlite3
import struct

import pytest

from solmon.base58 import b58decode, b58encode
from solmon.registry import ProgramRegistry, SlotClock
from solmon.rpc import LOADER, SLOT_WINDOW, RpcFailed, SolanaRpc
from solmon.store import SolStore
from solmon.tests.conftest import FIXTURES
from solmon.tests.fakes import FakeClock, HttpStatus

AIRC, AIRC_DATA = "2Sm78hwZ2NZtZKh2HBCX2R4RCP1Zu1SzTTK33bXbeUcf", "DLRAPZo17mddcDzdZsUtFNa6HAUmobVFFfj2tixzJaWS"
OTHER, OTHER_DATA = "36QPLjo8EtXBcMwhZQ1dz458dTUzvBYHeXQDj7Pr5GNx", "Eg6JeJQyHZXrJCCZ6uaH3FzGc2npvfHQZNYKec4qT83P"
WINDOW = 7388                                   # номер окна из 65 536 слотов, куда попал деплой AIRC-20
SLOT, NOW = 484232250, 1797862920


class Chain:
    """Поддельная сеть: программы, их байткод и подписи."""

    def __init__(self, node):
        self.programs = {}                      # programdata → (программа, слот, байткод)
        self.owners = {}                        # programdata → кто может обновить; None — никто
        self.history = {}                       # адрес → времена подписей, новые первыми
        self.node = node
        node.methods.update(getFirstAvailableBlock=lambda: 0, getProgramAccounts=self.accounts, getAccountInfo=self.account,
                            getSignaturesForAddress=self.signatures)

    def deploy(self, programdata, program, slot, code=b"\0" * 64, owner=bytes(32)):
        self.programs[programdata] = (program, slot, code)
        self.owners[programdata] = owner

    def accounts(self, program, config):
        if program != LOADER:                               # автоматы площадки: здесь их нет
            return []
        first = config["filters"][0]
        if "dataSize" in first and len(config["filters"]) == 1:
            from solmon.base58 import b58decode

            return [{"pubkey": p, "account": {"data": [base64.b64encode(b58decode(pd)).decode(), "base64"]}}
                    for pd, (p, _, _) in self.programs.items() if p]
        if "dataSize" in first:
            wanted = config["filters"][1]["memcmp"]["bytes"] if len(config["filters"]) > 1 else None
            return [{"pubkey": p, "account": {"data": [base64.b64encode(b"").decode(), "base64"]}}
                    for pd, (p, _, _) in self.programs.items() if pd == wanted and p]
        from solmon.base58 import b58decode

        high = struct.unpack("<Q", b"\0\0" + b58decode(config["filters"][1]["memcmp"]["bytes"]))[0] // SLOT_WINDOW
        return [{"pubkey": pd, "account": {"space": len(code) + 45, "data": [
                    base64.b64encode(struct.pack("<IQ", 3, slot)).decode(), "base64"]}}
                for pd, (_, slot, code) in self.programs.items() if slot // SLOT_WINDOW == high]

    def account(self, address, _config):
        if address not in self.programs:
            return {"value": None}
        _, slot, code = self.programs[address]
        owner = self.owners[address]
        raw = struct.pack("<IQ", 3, slot) + (b"\0" + bytes(32) if owner is None else b"\1" + owner) + code
        return {"value": {"owner": "loader", "space": len(raw), "data": [base64.b64encode(raw).decode(), "base64"]}}

    def signatures(self, address, _config):
        return [{"signature": str(i), "slot": 1, "blockTime": ts, "err": None}
                for i, ts in enumerate(self.history.get(address, []))]


@pytest.fixture
async def store():
    opened = await SolStore.open("sqlite:///:memory:")
    yield opened
    await opened.close()


@pytest.fixture
async def chain(nodes):
    return Chain(await nodes())


@pytest.fixture
def registry(session, chain, store):
    clock = FakeClock()
    rpc = SolanaRpc(session, [chain.node.url], clock=clock, sleep=clock.sleep)
    return ProgramRegistry(rpc, store, horizon_days=14)


@pytest.fixture(scope="module")
def airc_code():
    return gzip.decompress((FIXTURES / "airc_bytecode.bin.gz").read_bytes())


def at(slot=SLOT + 500, ts=NOW + 108):
    return SlotClock(slot, ts)


def test_slot_clock_goes_both_ways():
    clock = SlotClock(484691639, 1797962400)        # 22.12 18:00 UTC
    assert abs(clock.ts(484608677) - 1797944400) < 60       # 13:00: пять часов назад, ошибка меньше минуты


async def test_new_program_is_found_and_read(registry, chain, airc_code):
    chain.deploy(AIRC_DATA, AIRC, SLOT, airc_code)
    [info] = await registry.scan(at())
    assert (info.program, info.protocol, info.tick, info.supply, info.domains) == \
        (AIRC, "airc-20", "airc", 21000, ("airc20.com",))
    assert abs(info.deploy_ts - NOW) <= 2


async def test_wallet_that_controls_the_program_is_known(registry, chain, store):
    """По нему копию отличают от новой версии той же команды."""
    chain.deploy(AIRC_DATA, AIRC, SLOT, owner=b58decode("2PDaqC2gGvK1irqfkm7CG6WmZRiFzT4VWnWjTPKktxS5"))
    chain.deploy(OTHER_DATA, OTHER, SLOT + 1, owner=None)
    owners = {info.program: info.authority for info in await registry.scan(at())}
    assert owners == {AIRC: "2PDaqC2gGvK1irqfkm7CG6WmZRiFzT4VWnWjTPKktxS5", OTHER: None}
    assert {info.program: info.authority for info in await store.programs.since(0)} == owners


async def test_base_of_the_previous_version_still_opens(tmp_path):
    """На сервере база уже есть, и колонки с хозяином в ней нет."""
    path = tmp_path / "solmon.db"
    with contextlib.closing(sqlite3.connect(path)) as old:
        old.execute("CREATE TABLE programs (programdata TEXT PRIMARY KEY, program TEXT NOT NULL, deploy_slot BIGINT NOT "
                    "NULL, deploy_ts BIGINT NOT NULL, first_ts BIGINT, name TEXT, protocol TEXT, tick TEXT, amount TEXT, "
                    "supply BIGINT, instructions TEXT NOT NULL, domains TEXT NOT NULL, calls TEXT NOT NULL)")
        old.execute("INSERT INTO programs VALUES ('pd', 'p', 5, 6, NULL, NULL, 'airc-20', 'airc', '1000', 21000, '[]', "
                    "'[]', '[]')")
        old.commit()
    for owner in (None, "wallet"):                              # второе открытие колонку уже застаёт
        opened = await SolStore.open(f"sqlite:///{path.as_posix()}")
        try:
            [info] = await opened.programs.since(0)
            assert (info.tick, info.authority) == ("airc", owner)
            await opened.programs.save(dataclasses.replace(info, authority="wallet"))
        finally:
            await opened.close()


async def test_known_program_costs_nothing(registry, chain):
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    await registry.scan(at())
    before = chain.node.count("getAccountInfo")
    assert await registry.scan(at(SLOT + 1500)) == []
    assert chain.node.count("getAccountInfo") == before


async def test_upgrade_is_read_again(registry, chain, airc_code):
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    await registry.scan(at())
    chain.deploy(AIRC_DATA, AIRC, SLOT + 1000, airc_code)
    [info] = await registry.scan(at(SLOT + 1500))
    assert info.protocol == "airc-20" and info.deploy_slot == SLOT + 1000


async def test_closed_program_is_skipped(registry, chain):
    """Боты деплоят и тут же закрывают: счёт в списке ещё есть, а программы уже нет."""
    chain.deploy(AIRC_DATA, None, SLOT)
    assert await registry.scan(at()) == []


async def test_failure_on_one_program_is_retried_next_time(registry, chain):
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    chain.deploy(OTHER_DATA, OTHER, SLOT + 1)
    read, broken = chain.account, {AIRC_DATA}

    def account(address, config):
        if address in broken:
            raise HttpStatus(500)
        return read(address, config)

    chain.node.methods["getAccountInfo"] = account
    assert [i.program for i in await registry.scan(at())] == [OTHER]
    broken.clear()
    assert [i.program for i in await registry.scan(at(SLOT + 1000))] == [AIRC]


async def test_first_scan_looks_back_over_the_horizon(registry, chain):
    old = SLOT - 10 * SLOT_WINDOW               # около 40 часов назад
    chain.deploy(AIRC_DATA, AIRC, old)
    assert [i.program for i in await registry.scan(at())] == [AIRC]


async def test_deploy_at_the_end_of_the_previous_window_is_not_lost(registry, chain):
    edge = (SLOT // SLOT_WINDOW + 1) * SLOT_WINDOW
    await registry.scan(at(edge - 100))
    chain.deploy(AIRC_DATA, AIRC, edge - 10)
    assert [i.program for i in await registry.scan(at(edge + 900))] == [AIRC]


async def test_recent_programs_by_address(registry, chain):
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    await registry.scan(at())
    assert registry.recent[AIRC].programdata == AIRC_DATA


async def test_many_unknown_programs_are_named_by_one_request(registry, chain):
    from solmon.base58 import b58encode

    for i in range(40):
        chain.deploy(b58encode(bytes([9]) * 31 + bytes([i])), b58encode(bytes([8]) * 31 + bytes([i])), SLOT + i)
    assert len(await registry.scan(at())) == 40
    singles = [params for method, params in chain.node.calls
               if method == "getProgramAccounts" and len(params[1]["filters"]) == 2 and "dataSize" in params[1]["filters"][0]]
    assert singles == []


async def test_registry_survives_a_restart(session, registry, chain, store):
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    await registry.scan(at())
    clock = FakeClock()
    again = ProgramRegistry(SolanaRpc(session, [chain.node.url], clock=clock, sleep=clock.sleep), store, horizon_days=14)
    before = chain.node.count("getAccountInfo")
    assert await again.scan(at(SLOT + 1500)) == []
    assert again.recent[AIRC].program == AIRC and chain.node.count("getAccountInfo") == before


async def test_first_deploy_is_the_oldest_signature_of_the_code_account(registry, chain):
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    chain.history[AIRC_DATA] = [NOW, NOW - 86400 * 40]
    await registry.scan(at())
    assert (await registry.with_first_deploy(AIRC)).first_ts == NOW - 86400 * 40
    await registry.with_first_deploy(AIRC)
    assert chain.node.count("getSignaturesForAddress") == 1     # ответ не меняется, второй раз не спрашиваем


async def test_endless_history_means_an_old_program(registry, chain):
    """У pump.fun счёт кода стоит в тысячах чужих транзакций: до первой подписи одной страницей не дойти."""
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    chain.history[AIRC_DATA] = [NOW] * 1000
    await registry.scan(at())
    assert (await registry.with_first_deploy(AIRC)).first_ts == 0


async def test_node_with_a_short_history_does_not_make_programs_young(registry, chain):
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    chain.node.methods["getFirstAvailableBlock"] = lambda: SLOT - 100
    await registry.scan(at())
    with pytest.raises(RpcFailed):
        await registry.with_first_deploy(AIRC)
    assert registry.recent[AIRC].first_ts is None


async def test_unknown_program_has_no_info(registry):
    assert await registry.with_first_deploy(OTHER) is None


async def test_restart_continues_from_the_last_scan(registry, chain, store, session):
    """Первый обход — 14 дней, 86 запросов под лимитом узла. После перезапуска смотрится только то, что прошло без нас."""
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    await registry.scan(at())
    before = len(chain.node.calls)
    clock = FakeClock()
    again = ProgramRegistry(SolanaRpc(session, [chain.node.url], clock=clock, sleep=clock.sleep), store, horizon_days=14)
    chain.deploy(OTHER_DATA, OTHER, SLOT + 1000)
    assert [info.program for info in await again.scan(at(SLOT + 1500))] == [OTHER]
    assert len(chain.node.calls) - before <= 5 and set(again.recent) == {AIRC, OTHER}


async def test_unread_program_is_not_lost_by_a_restart(registry, chain, store, session):
    chain.deploy(AIRC_DATA, AIRC, SLOT)
    working, chain.node.methods["getAccountInfo"] = chain.node.methods["getAccountInfo"], lambda *_: (_ for _ in ()).throw(HttpStatus(500))
    assert await registry.scan(at()) == []
    chain.node.methods["getAccountInfo"] = working
    clock = FakeClock()
    again = ProgramRegistry(SolanaRpc(session, [chain.node.url], clock=clock, sleep=clock.sleep), store, horizon_days=14)
    assert [info.program for info in await again.scan(at(SLOT + SLOT_WINDOW * 3))] == [AIRC]


async def test_owner_unknown_to_the_first_database_is_read_at_the_start(registry, session, chain, store, airc_code):
    """База первой версии хозяина не хранила, и AIRC-20 записана в неё без кошелька. Без него новая версия от той же
    команды сошла бы за чужую копию, а о копиях монитор молчит. Прочие программы на это не проверяются: их тысячи."""
    chain.deploy(AIRC_DATA, AIRC, SLOT, airc_code, owner=b"\7" * 32)
    chain.deploy(OTHER_DATA, OTHER, SLOT + 1, owner=b"\7" * 32)
    for info in await registry.scan(at()):
        await store.programs.save(dataclasses.replace(info, authority=None))
    chain.node.calls.clear()
    clock = FakeClock()
    def restart():
        return ProgramRegistry(SolanaRpc(session, [chain.node.url], clock=clock, sleep=clock.sleep), store, horizon_days=14)
    restarted = restart()
    assert await restarted.scan(at()) == []                         # и новостью она от этого не станет
    wallet = b58encode(b"\7" * 32)
    assert (restarted.recent[AIRC].authority, restarted.recent[OTHER].authority) == (wallet, None)
    assert {info.program: info.authority for info in await store.programs.since(0)} == {AIRC: wallet, OTHER: None}
    assert [params[0] for method, params in chain.node.calls if method == "getAccountInfo"] == [AIRC_DATA]
    await restart().scan(at())
    assert chain.node.count("getAccountInfo") == 1                  # второй раз спрашивать незачем


async def test_closed_program_keeps_its_unknown_owner(registry, session, chain, store, airc_code):
    chain.deploy(AIRC_DATA, AIRC, SLOT, airc_code)
    [info] = await registry.scan(at())
    await store.programs.save(dataclasses.replace(info, authority=None))
    chain.programs.clear()
    clock = FakeClock()
    restarted = ProgramRegistry(SolanaRpc(session, [chain.node.url], clock=clock, sleep=clock.sleep), store, horizon_days=14)
    await restarted.scan(at())
    assert restarted.recent[AIRC].authority is None


async def test_silent_node_does_not_stop_the_start_for_an_owner(registry, session, chain, store, airc_code):
    chain.deploy(AIRC_DATA, AIRC, SLOT, airc_code, owner=b"\7" * 32)
    [info] = await registry.scan(at())
    await store.programs.save(dataclasses.replace(info, authority=None))
    chain.node.methods["getAccountInfo"] = lambda *_: (_ for _ in ()).throw(HttpStatus(500))
    clock = FakeClock()
    restarted = ProgramRegistry(SolanaRpc(session, [chain.node.url], clock=clock, sleep=clock.sleep), store, horizon_days=14)
    await restarted.scan(at())
    assert restarted.recent[AIRC].tick == "airc" and restarted.recent[AIRC].authority is None

"""Клиент JSON-RPC Solana: лимиты по методам, запасные узлы, типы вместо словарей.

Публичный узел ограничивает каждый метод отдельно (заголовок x-ratelimit-method-limit, 22.12.2026: getBlock 6,
getSignaturesForAddress и getTransaction 10, getProgramAccounts 10, getAccountInfo 50 за 10 секунд). Поэтому клиент
ждёт сам, а не ловит отказы. Адрес узла может содержать ключ: в тексты ошибок и в лог он не попадает.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import struct
import time
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Mapping, Sequence

import aiohttp

from monitor.settings import SettingsError
from solmon.base58 import b58encode

log = logging.getLogger("solmon.rpc")

MAINNET = "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"         # хэш первого блока, сверен на двух узлах 22.12.2026
LOADER = "BPFLoaderUpgradeab1e11111111111111111111111"
WINDOW_SEC = 10.0
TRIES = 4
FORBIDDEN_SEC = 3600.0
NO_METHOD = -32601
SKIPPED = frozenset({-32007, -32009})           # слот пропущен лидером: блока нет и не будет
# Лимит в теле ответа, узел отстал, блок ещё не готов, архив истории не ответил («please try again»)
BUSY = frozenset({-32005, -32004, -32014, -32016, -32019, 429})
ARCHIVE_SLOT = 1_000_000                        # история с первых дней сети: таких узлов меньшинство
SLOT_WINDOW = 1 << 16                           # столько слотов накрывает один запрос деплоев, около четырёх часов


class RpcFailed(Exception):
    def __init__(self, method: str, reason: str, code: int | None = None):
        super().__init__(f"{method}: {reason}")
        self.code = code


@dataclass(frozen=True)
class Block:
    slot: int
    ts: int
    transactions: list[Any]


@dataclass(frozen=True)
class Signature:
    signature: str
    slot: int
    ts: int
    ok: bool


@dataclass(frozen=True)
class Account:
    owner: str
    space: int
    data: bytes
    lamports: int = 0


@dataclass(frozen=True)
class Deploy:
    """Счёт с байткодом: у обновлённой программы слот — последнего обновления, а не первого деплоя."""

    programdata: str
    slot: int
    size: int


@dataclass
class _Node:
    name: str
    url: str
    paused_until: float = 0.0
    first_slot: int | None = None       # с какого слота узел хранит историю; None — ещё не спрашивали
    forbidden: dict[str, float] = field(default_factory=dict)       # метод → до какого времени его здесь не спрашивать


class SolanaRpc:
    def __init__(self, session: aiohttp.ClientSession, urls: Sequence[str], *, limits: Mapping[str, int] | None = None,
                 timeout_sec: float = 30, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        if not urls:
            raise ValueError("не задан ни один узел RPC")
        self._session = session
        self._nodes = [_Node(f"узел {i + 1}", url) for i, url in enumerate(urls)]
        self._limits = dict(limits or {})
        self._timeout = aiohttp.ClientTimeout(total=timeout_sec)
        self._clock, self._sleep = clock, sleep
        self._recent: dict[str, deque[float]] = {}
        self.counts: Counter[str] = Counter()
        self.bytes = 0

    async def call(self, method: str, *params: Any, nodes: Sequence[_Node] | None = None) -> Any:
        reason, code = "нет ответа", None
        for attempt in range(TRIES):
            await self._respect_limit(method)
            node = await self._node(method, nodes or self._nodes)
            if node is None:
                reason = reason if attempt else "метод закрыт на всех узлах"
                break
            self.counts[method] += 1
            try:
                async with self._session.post(node.url, timeout=self._timeout, json={
                        "jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}) as response:
                    if response.status == 429:
                        self._pause(node, _seconds(response.headers.get("Retry-After"), 10.0))
                        reason = "лимит запросов"
                        continue
                    if response.status == 403:
                        reason = "HTTP 403"
                        self._forbid(node, method)
                        continue
                    if response.status != 200:
                        reason = f"HTTP {response.status}"
                        self._pause(node, 1.0 + attempt)
                        continue
                    body = await response.json(content_type=None)
                    self.bytes += response.content.total_bytes
            except (aiohttp.ClientError, TimeoutError, ValueError) as exc:      # текст исключения несёт адрес узла
                reason = type(exc).__name__
                self._pause(node, 1.0 + attempt)
                continue
            error = body.get("error")
            if error is None:
                return body.get("result")
            code = error.get("code")
            reason = f"{code} {str(error.get('message'))[:120]}"
            if code == NO_METHOD:
                self._forbid(node, method)
                continue
            if code not in BUSY:
                break
            self._pause(node, 2.0 + 2 * attempt)
        raise RpcFailed(method, reason, code)

    async def _respect_limit(self, method: str) -> None:
        limit = self._limits.get(method)
        if not limit:
            return
        recent = self._recent.setdefault(method, deque())
        while True:
            now = self._clock()
            while recent and now - recent[0] >= WINDOW_SEC:
                recent.popleft()
            if len(recent) < limit:
                recent.append(now)
                return
            await self._sleep(WINDOW_SEC - (now - recent[0]) + 0.01)

    async def _node(self, method: str, nodes: Sequence[_Node]) -> _Node | None:
        """Первый узел не на паузе; все на паузе — ждать того, кто освободится раньше. None — метод закрыт у всех."""
        now = self._clock()
        nodes = [node for node in nodes if node.forbidden.get(method, 0.0) <= now]
        if not nodes:
            return None
        ready = next((node for node in nodes if node.paused_until <= now), None)
        if ready is not None:
            return ready
        soonest = min(nodes, key=lambda node: node.paused_until)
        await self._sleep(soonest.paused_until - now)
        return soonest

    def _forbid(self, node: _Node, method: str) -> None:
        """PublicNode не отдаёт getProgramAccounts вовсе (403). Запасным для такого метода узел быть не может."""
        node.forbidden[method] = self._clock() + FORBIDDEN_SEC
        log.info("%s не отдаёт %s, следующий час метод спрашивается у других", node.name, method)

    def _pause(self, node: _Node, seconds: float) -> None:
        node.paused_until = self._clock() + seconds
        log.debug("%s на паузе %.0f с", node.name, seconds)

    async def check_network(self) -> None:
        """Чужая сеть — ошибка настроек сразу, а не молчащий монитор. Не ответивший узел старту не мешает."""
        for node in self._nodes:
            try:
                genesis = await self.call("getGenesisHash", nodes=[node])
            except RpcFailed as exc:
                log.warning("%s не ответил на старте: %s", node.name, exc)
                continue
            if genesis != MAINNET:
                raise SettingsError(f"{node.name} из rpc.http — не mainnet: проверьте SOLMON_RPC_HTTP")

    async def _archive(self, method: str) -> list[_Node]:
        """Узлы с полной историей. PublicNode хранит около 30 часов (замер 22.12.2026) и на вопрос о старом отвечает
        не отказом, а пустотой."""
        for node in self._nodes:
            if node.first_slot is None:
                try:
                    node.first_slot = int(await self.call("getFirstAvailableBlock", nodes=[node]))
                except (RpcFailed, TypeError, ValueError):
                    log.info("%s: глубина истории неизвестна", node.name)
        whole = [node for node in self._nodes if node.first_slot is not None and node.first_slot <= ARCHIVE_SLOT]
        if not whole:
            raise RpcFailed(method, "нет узла с полной историей")
        return whole

    # --- методы -------------------------------------------------------------------------------------

    async def slot(self) -> int:
        return int(await self.call("getSlot", {"commitment": "confirmed"}))

    async def block(self, slot: int) -> Block | None:
        """None — слот пропущен. Блок есть у всех узлов, поэтому спрашивают с конца списка: первый нужнее для истории и
        списка деплоев, а блоки — почти весь трафик монитора."""
        try:
            raw = await self.call("getBlock", slot, {
                "encoding": "json", "transactionDetails": "full", "rewards": False, "commitment": "confirmed",
                "maxSupportedTransactionVersion": 1}, nodes=self._nodes[::-1])
        except RpcFailed as exc:
            if exc.code in SKIPPED:
                return None
            raise
        return Block(slot, int(raw.get("blockTime") or 0), raw.get("transactions") or []) if raw else None

    async def signatures(self, address: str, *, limit: int = 1000, before: str | None = None,
                         until: str | None = None, whole: bool = False) -> list[Signature]:
        """Подписи адреса, новые первыми. whole — нужна вся история, а не то, что помнит первый попавшийся узел."""
        method = "getSignaturesForAddress"
        bounds = {name: value for name, value in (("before", before), ("until", until)) if value}
        rows = await self.call(method, address, {"limit": limit, **bounds},
                               nodes=await self._archive(method) if whole else None)
        return [Signature(row["signature"], int(row["slot"]), int(row.get("blockTime") or 0), row.get("err") is None)
                for row in rows or ()]

    async def transaction(self, signature: str) -> dict[str, Any] | None:
        return await self.call("getTransaction", signature, {
            "encoding": "json", "commitment": "confirmed", "maxSupportedTransactionVersion": 1})

    async def account(self, address: str, *, offset: int | None = None, length: int | None = None) -> Account | None:
        config: dict[str, Any] = {"encoding": "base64", "commitment": "confirmed"}
        if length is not None:
            config["dataSlice"] = {"offset": offset or 0, "length": length}
        return _account((await self.call("getAccountInfo", address, config) or {}).get("value"))

    async def accounts(self, addresses: Sequence[str]) -> list[Account | None]:
        """До ста счетов одним запросом, в том же порядке. None — счёта нет."""
        if not addresses:
            return []
        config = {"encoding": "base64", "commitment": "confirmed"}
        answer = await self.call("getMultipleAccounts", list(addresses), config) or {}
        return [_account(value) for value in answer.get("value") or ()]

    async def deploys(self, slot: int) -> list[Deploy]:
        """Программы, чей последний деплой попал в то же окно из 65 536 слотов, что и slot."""
        rows = await self.call("getProgramAccounts", LOADER, {
            "encoding": "base64", "dataSlice": {"offset": 0, "length": 12}, "filters": [
                {"memcmp": {"offset": 0, "bytes": b58encode(struct.pack("<I", 3))}},             # вид счёта: ProgramData
                {"memcmp": {"offset": 6, "bytes": b58encode(struct.pack("<Q", slot)[2:])}}]})  # старшие байты слота
        found = []
        for row in rows or ():
            _, deployed = struct.unpack_from("<IQ", base64.b64decode(row["account"]["data"][0]))
            found.append(Deploy(row["pubkey"], deployed, int(row["account"].get("space") or 0)))
        return found

    async def accounts_of(self, program: str, kind: bytes) -> dict[str, bytes]:
        """Все счета программы, которые начинаются с kind: адрес → данные."""
        rows = await self.call("getProgramAccounts", program, {
            "encoding": "base64", "filters": [{"memcmp": {"offset": 0, "bytes": b58encode(kind)}}]})
        return {row["pubkey"]: base64.b64decode(row["account"]["data"][0]) for row in rows or ()}

    async def program_of(self, programdata: str) -> str | None:
        """Адрес программы по счёту с её байткодом: обратной ссылки в нём нет."""
        rows = await self.call("getProgramAccounts", LOADER, {
            "encoding": "base64", "dataSlice": {"offset": 0, "length": 0},
            "filters": [{"dataSize": 36}, {"memcmp": {"offset": 4, "bytes": programdata}}]})
        return rows[0]["pubkey"] if rows else None

    async def all_programs(self) -> dict[str, str]:
        """Счёт с байткодом → программа, для всех программ сети сразу: 94 тысячи строк, 25 МБ."""
        rows = await self.call("getProgramAccounts", LOADER, {
            "encoding": "base64", "dataSlice": {"offset": 4, "length": 32}, "filters": [{"dataSize": 36}]})
        return {b58encode(base64.b64decode(row["account"]["data"][0])): row["pubkey"] for row in rows or ()}


def _seconds(value: str | None, default: float) -> float:
    try:
        return min(120.0, max(1.0, float(value))) if value else default
    except ValueError:
        return default


def _account(value: dict[str, Any] | None) -> Account | None:
    if not value:
        return None
    return Account(owner=value["owner"], space=int(value.get("space") or 0), data=base64.b64decode(value["data"][0]),
                   lamports=int(value.get("lamports") or 0))

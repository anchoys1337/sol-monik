"""Подписка на счета коллекций Metaplex Core: уведомление на каждый минт, без единого запроса.

Публичные узлы держат подписку от десятков секунд до минут (замер 22.12.2026), поэтому обрыв здесь — обычное дело:
клиент переподключается сам, по кругу между узлами. Адрес узла может нести ключ и в лог не попадает.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from typing import Any, Awaitable, Callable, Sequence

import aiohttp

from solmon.base58 import b58encode
from solmon.core_nft import COLLECTION_KEY, CoreCollection, parse_collection
from solmon.fingerprint import CORE

log = logging.getLogger("solmon.feed")

SUBSCRIBE = {"jsonrpc": "2.0", "id": 1, "method": "programSubscribe", "params": [CORE, {
    "encoding": "base64", "commitment": "confirmed",
    "filters": [{"memcmp": {"offset": 0, "bytes": b58encode(bytes([COLLECTION_KEY]))}}]}]}
HEARTBEAT_SEC = 20
MAX_PAUSE_SEC = 60
CLOSE_SEC = 1.0


class _Lost(Exception):
    """Подписки больше нет; текст — почему."""


class CoreFeed:
    def __init__(self, session: aiohttp.ClientSession, urls: Sequence[str], *, on_open: Callable[[int], None],
                 on_collection: Callable[[int, str, CoreCollection], None], connect_sec: float = 15,
                 silence_sec: float = 120, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep):
        """silence_sec — коллекции Core меняются раз в несколько секунд; дольше молчит только мёртвая подписка. С десятью
        минутами 23.12.2026 монитор был слеп с 11:07 до 11:17 UTC."""
        self._session, self._urls = session, list(urls)
        self._on_open, self._on_collection = on_open, on_collection
        self._connect, self._silence = connect_sec, silence_sec
        self._clock, self._sleep = clock, sleep
        self.opened = 0                         # сколько раз подписка открывалась
        self.updates = 0

    async def run(self) -> None:
        turn = failures = 0
        while True:
            node, before = turn % len(self._urls), self.updates
            try:
                await self._listen(self._urls[node])
            except (_Lost, aiohttp.ClientError, TimeoutError, OSError) as exc:
                reason = str(exc) if isinstance(exc, _Lost) else type(exc).__name__     # текст ошибки несёт адрес узла
                log.info("подписка на Core, узел %d: %s", node + 1, reason)
            except Exception:  # noqa: BLE001 — счётчики минтов не должны умолкнуть из-за одной ошибки
                log.exception("подписка на Core, узел %d: неожиданная ошибка", node + 1)
            if self.updates > before:           # узел работал: начать снова с первого, он держит подписку дольше
                turn = failures = 0
            else:
                turn, failures = turn + 1, failures + 1
            await self._sleep(min(MAX_PAUSE_SEC, 2 ** min(failures, 10)))

    async def _listen(self, url: str) -> None:
        # Отдельный срок на рукопожатие: публичный узел умеет принять соединение и не ответить ничего. Прощаться с
        # узлом тоже долго не стоит: по умолчанию клиент ждал бы его ответа десять секунд, без счётчиков.
        socket = await asyncio.wait_for(self._session.ws_connect(
            url, heartbeat=HEARTBEAT_SEC, max_msg_size=0, timeout=aiohttp.ClientWSTimeout(ws_close=CLOSE_SEC)),
            self._connect)
        async with socket:
            await socket.send_json(SUBSCRIBE)
            while True:
                message = await asyncio.wait_for(socket.receive(), self._silence)
                if message.type is not aiohttp.WSMsgType.TEXT:
                    raise _Lost(f"соединение закрыто ({message.type.name}, код {socket.close_code})")
                self._take(message.data)

    def _take(self, text: str) -> None:
        try:
            body = json.loads(text)
        except ValueError:
            return
        if not isinstance(body, dict):
            return
        if body.get("id") == SUBSCRIBE["id"]:
            if "result" not in body:
                raise _Lost(f"подписка отвергнута: {(body.get('error') or {}).get('code')}")
            self.opened += 1
            self._on_open(int(self._clock()))
            return
        params = body.get("params")
        if not isinstance(params, dict):
            return
        if "result" not in params:              # так PublicNode сообщает, что подписка умерла
            raise _Lost("узел прекратил подписку")
        found = _collection(params["result"])
        if found is not None:
            self.updates += 1
            self._on_collection(int(self._clock()), *found)


def _collection(result: Any) -> tuple[str, CoreCollection] | None:
    try:
        value = result["value"]
        collection = parse_collection(base64.b64decode(value["account"]["data"][0]))
        return (value["pubkey"], collection) if collection is not None else None
    except (KeyError, IndexError, TypeError, ValueError):
        return None

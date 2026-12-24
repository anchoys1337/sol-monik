"""Поддельные узлы Solana для тестов: настоящие серверы HTTP и WebSocket. Ответы HTTP задаёт словарь «метод → функция от
параметров», сообщения подписки — сценарий."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable

from aiohttp import web
from aiohttp.test_utils import TestServer


class NodeError(Exception):
    def __init__(self, code: int, message: str = "ошибка узла"):
        super().__init__(message)
        self.code, self.message = code, message


class HttpStatus(Exception):
    def __init__(self, status: int, headers: dict[str, str] | None = None):
        super().__init__(status)
        self.status, self.headers = status, headers or {}


class FakeNode:
    def __init__(self) -> None:
        self.methods: dict[str, Callable[..., Any]] = {}
        self.calls: list[tuple[str, list]] = []
        self.server: TestServer | None = None

    def count(self, method: str) -> int:
        return sum(1 for name, _ in self.calls if name == method)

    @property
    def url(self) -> str:
        return str(self.server.make_url("/key-SECRET"))

    async def handle(self, request: web.Request) -> web.StreamResponse:
        body = json.loads(await request.text())
        self.calls.append((body["method"], body["params"]))
        try:
            result = self.methods[body["method"]](*body["params"])
        except HttpStatus as exc:
            return web.Response(status=exc.status, headers=exc.headers, text="отказ")
        except NodeError as exc:
            return web.json_response({"jsonrpc": "2.0", "id": 1, "error": {"code": exc.code, "message": exc.message}})
        return web.json_response({"jsonrpc": "2.0", "id": 1, "result": result})

    async def start(self) -> "FakeNode":
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self.server = TestServer(app)
        await self.server.start_server()
        return self


class FakeClock:
    """Часы, которые идут только от sleep(): тест лимитов не ждёт по-настоящему."""

    def __init__(self, now: float = 1000.0):
        self.now = now
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class FakeFeed:
    """Поддельный WebSocket узла. Сценарий — по списку на каждое подключение: словари уходят клиенту как JSON, строка —
    как есть, "close" закрывает соединение, "hang" не отвечает на рукопожатие, остаток сценария кончился — тишина."""

    def __init__(self, *sessions: list) -> None:
        self.sessions = list(sessions)
        self.subscribed: list[dict] = []
        self.opened = 0
        self.server: TestServer | None = None
        self._release = asyncio.Event()

    @property
    def url(self) -> str:
        return str(self.server.make_url("/key-SECRET")).replace("http", "ws", 1)

    async def handle(self, request: web.Request) -> web.StreamResponse:
        script = self.sessions[self.opened] if self.opened < len(self.sessions) else []
        self.opened += 1
        if script[:1] == ["hang"]:
            await self._release.wait()
            return web.Response(status=503)
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        self.subscribed.append(json.loads((await socket.receive()).data))
        for step in script:
            if step == "close":
                await socket.close()
                return socket
            await socket.send_str(step if isinstance(step, str) else json.dumps(step))
        await self._release.wait()
        return socket

    async def start(self) -> "FakeFeed":
        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", self.handle)
        self.server = TestServer(app)
        await self.server.start_server()
        return self

    async def stop(self) -> None:
        self._release.set()
        await self.server.close()

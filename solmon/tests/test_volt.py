"""Volt: floor, объём и продажи коллекции по её адресу в сети. Ответ чужой, поэтому не число — это «неизвестно»."""

from __future__ import annotations

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from solmon.volt import Listing, Volt

AGENTS = "HU948jKxNBbDXXUVFJSq4jejCq7HNtbP2JW9z8ndycwJ"
# Живой ответ 23.12.2026 в 23:22 UTC, лишние поля убраны
FOUND = {"id": "airc-agents", "name": "AIRC Agents", "image_url": "https://img.volt3.io/1.webp", "addresses": [AGENTS],
         "floor_all_in_sol": 0.07245, "volume_sol": {"1h": 0.0309575, "7d": 4.8930325, "all": 4.8930325},
         "sales": {"1h": 1, "7d": 52, "all": 52}, "index_state": "ready"}
UNKNOWN = {"id": "caeligena-genesis", "name": "Caeligena Genesis", "image_url": None, "floor_all_in_sol": None,
           "volume_sol": None, "sales": None, "index_state": "not_indexed"}


@pytest.fixture
async def volt(session):
    """Поддельный Volt: ответ — volt.reply, адреса запросов — volt.asked."""
    asked = []

    async def handle(request):
        asked.append(request.path_qs)
        status, body = client.reply
        return web.json_response(body, status=status)

    app = web.Application()
    app.router.add_get("/{tail:.*}", handle)
    server = TestServer(app)
    await server.start_server()
    client = Volt(session, base_url=str(server.make_url("/v1")))
    client.reply, client.asked = (200, FOUND), asked
    yield client
    await server.close()


async def test_collection_is_found_by_its_address(volt):
    assert await volt.collection(AGENTS) == Listing("AIRC Agents", "https://img.volt3.io/1.webp", floor=0.07245,
                                                    volume_7d=4.8930325, sales_7d=52)
    assert volt.asked == [f"/v1/collections/{AGENTS}"]


async def test_collection_without_an_index_is_unknown_not_dead(volt):
    """Мелочь Volt не считает: пусто здесь не значит, что продаж не было."""
    volt.reply = (200, UNKNOWN)
    assert await volt.collection(AGENTS) == Listing("Caeligena Genesis")


@pytest.mark.parametrize("strange", [{"volume_sol": [], "sales": "52", "floor_all_in_sol": "0.07"},
                                     {"volume_sol": {"7d": None}, "sales": {"7d": True}, "floor_all_in_sol": -1},
                                     {"volume_sol": {"7d": float("nan")}, "sales": {"7d": []}, "floor_all_in_sol": 0}])
async def test_only_numbers_are_numbers(volt, strange):
    volt.reply = (200, {**FOUND, **strange})
    found = await volt.collection(AGENTS)
    assert (found.floor, found.volume_7d, found.sales_7d) == (None, None, None)


@pytest.mark.parametrize("reply", [(404, {"error": "not found"}), (200, []), (200, None)])
async def test_unknown_collection_is_none(volt, reply):
    volt.reply = reply
    assert await volt.collection(AGENTS) is None


@pytest.mark.parametrize("status", [403, 429, 500])
async def test_refusal_is_told_to_the_caller(volt, status):
    volt.reply = (status, None)
    with pytest.raises(aiohttp.ClientResponseError) as refused:
        await volt.collection(AGENTS)
    assert refused.value.status == status


async def test_strange_name_and_image_are_not_taken(volt):
    volt.reply = (200, {**FOUND, "name": " ", "image_url": "javascript:alert(1)"})
    found = await volt.collection(AGENTS)
    assert (found.name, found.image_url) == (None, None)

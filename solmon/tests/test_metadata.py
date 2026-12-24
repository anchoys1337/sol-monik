"""Метаданные коллекции: сайт проекта и картинка. Адрес файла пишет автор коллекции, поэтому ходим только в хранилища."""

from __future__ import annotations

import json

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from solmon.metadata import MetadataReader, web_address, web_url

BODY = {"name": "STICKVERSE", "image": "https://gateway.irys.xyz/pic", "external_url": "https://stickverse.io"}


@pytest.fixture
async def storage(session):
    replies, hits = {}, []

    async def handle(request):
        hits.append(request.path)
        status, body, headers = replies.get(request.path, (404, "", {}))
        return web.Response(status=status, text=body, headers=headers)

    app = web.Application()
    app.router.add_get("/{tail:.*}", handle)
    server = TestServer(app)
    await server.start_server()
    reader = MetadataReader(session, hosts=("127.0.0.1",), schemes=("http",))
    reader.replies, reader.hits, reader.base = replies, hits, str(server.make_url("/")).rstrip("/")
    yield reader
    await server.close()


async def test_site_and_image(storage):
    storage.replies["/c.json"] = (200, json.dumps(BODY), {})
    found = await storage.read(f"{storage.base}/c.json")
    assert (found.site, found.image) == ("https://stickverse.io", "https://gateway.irys.xyz/pic")


@pytest.mark.parametrize("address, good", [
    ("https://i.example/a.png?x=1", True), ("http://i.example/a", True), ("https://", False), ("https://[x", False),
    ("https://localhost/a", False), ("https://i.example/a b.png", False), ("https://i.example/\u202ea", False),
    ("javascript:alert(1)", False), ("https://i.example/" + "a" * 500, False), (None, False), (5, False)])
def test_only_an_address_discord_accepts_is_taken(address, good):
    """На кривой адрес Discord отвечает отказом, и пропала бы вся карточка."""
    assert web_url(address) == (address if good else None)


async def test_redirect_inside_the_storage_is_followed(storage):
    """arweave.net всегда отвечает переадресацией на поддомен."""
    storage.replies["/a"] = (302, "", {"Location": f"{storage.base}/b"})
    storage.replies["/b"] = (200, json.dumps(BODY), {})
    assert (await storage.read(f"{storage.base}/a")).site == "https://stickverse.io"


async def test_redirect_elsewhere_is_not_followed(storage):
    storage.replies["/a"] = (302, "", {"Location": "http://169.254.169.254/latest"})
    assert await storage.read(f"{storage.base}/a") is None


@pytest.mark.parametrize("uri", ["file:///etc/passwd", "http://localhost:1/x", "https://127.0.0.1/x", "", "ipfs://",
                                 "https://intranet/x", "https://bucket.s3.amazonaws.com/x.json"])
async def test_dangerous_and_faceless_hosts_give_nothing(session, uri):
    assert await MetadataReader(session).read(uri) is None


@pytest.mark.parametrize("uri,site", [
    ("https://animanft.com/meta/collection.json", "https://animanft.com"),
    ("https://meta.huma.finance/prime/0-day.json", "https://huma.finance"),
    ("https://arweave.net.evil.com/x", "https://arweave.net.evil.com")])
async def test_file_on_the_project_server_names_the_project(uri, site):
    """Свой сервер метаданных — это домен проекта. Самого запроса туда нет: session здесь None."""
    assert (await MetadataReader(None).read(uri)).site == site


@pytest.mark.parametrize("uri", ["https://gateway.pinit.io/ipfs/QmV/0", "https://gateway.irys.xyz/2wvb"])
async def test_files_in_a_known_storage_are_read(uri):
    """pinit.io — хранилище LaunchMyNFT, на котором прошли самые громкие минты осени 2026."""
    asked = []

    class Session:
        def get(self, address, **_):
            asked.append(address)
            raise aiohttp.ClientConnectionError

    assert await MetadataReader(Session()).read(uri) is None and asked == [uri]


@pytest.mark.parametrize("body", ["not json", "[]", json.dumps({"name": "x"}), "{" + " " * 300_000 + "}"],
                         ids=["text", "list", "nothing useful", "too big"])
async def test_useless_file_gives_nothing(storage, body):
    storage.replies["/c"] = (200, body, {})
    assert await storage.read(f"{storage.base}/c") is None


@pytest.mark.parametrize("uri,expected", [
    ("ipfs://QmX/collection.json", "https://ipfs.io/ipfs/QmX/collection.json"),
    ("ar://abc", "https://arweave.net/abc"),
    ("https://gateway.irys.xyz/2wvb", "https://gateway.irys.xyz/2wvb"),
    ("https://crossmint.myfilebase.com/ipfs/Qmf6", "https://crossmint.myfilebase.com/ipfs/Qmf6"),
])
def test_storage_addresses(uri, expected):
    assert web_address(uri) == expected


async def test_site_that_is_not_a_web_address_is_dropped(storage):
    storage.replies["/c"] = (200, json.dumps({**BODY, "external_url": "javascript:alert(1)", "image": 5}), {})
    assert await storage.read(f"{storage.base}/c") is None

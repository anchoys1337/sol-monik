"""Старты LaunchMyNFT: счета автоматов и ответ площадки — живые, снятые 24.12.2026."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from solmon.base58 import b58decode
from solmon.launchpad import LaunchMyNft, Page, Phase, parse_launch, supply_in
from solmon.tests.conftest import FIXTURES

LAUNCHES = json.loads((FIXTURES / "launches.json").read_text(encoding="utf-8"))
BEAVERS = LAUNCHES["THE BEAVERS"]
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"


def account(name):
    return base64.b64decode(LAUNCHES[name]["data"])


def at(text):
    return int(datetime.strptime(text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())


def test_launch_is_read_from_the_account():
    launch = parse_launch(account("THE BEAVERS"))
    assert (launch.name, launch.collection, launch.supply) == \
        ("THE BEAVERS", "ENiyWHi8npixcoeoe9FA5MGF2unytUx3Hn4xX748BjDj", 1111)
    assert launch.phases == (Phase("Public", at("2027-01-11 15:00:07"), True, "0.1 SOL"),
                             Phase("TEAM MINT", at("2027-01-10 14:00:47"), False, "FREE"))


def test_mint_opens_when_it_opens_for_everybody():
    """Белый список чужой: ждать нужно фазу для всех."""
    vibe = parse_launch(account("VIBE"))
    assert [(phase.name, phase.public, phase.price) for phase in vibe.phases] == \
        [("Snails/Joits", False, "FREE"), ("Listed", False, "0.025 SOL"), ("Public", True, "0.042 SOL")]
    assert vibe.opens == vibe.phases[2]


@pytest.mark.parametrize("name, supply, phases", [
    ("ends", 336, [("Phase 1", True, "0.0025 SOL"), ("Phase 2", True, "0.005 SOL")]),           # у фаз есть конец
    ("usdc", 5000, [("TREASURY", False, "FREE"), ("GTD", False, "20 USDC"), ("FCFS WL", False, "20 USDC"),
                    ("PUBLIC", False, "20 USDC"), ("OGs", False, "FREE")]),
    ("gate", 2026, [("$GIFT Holders", False, "FREE"), ("Public", True, "0.035 SOL")]),          # пускают с токеном
    ("token", 4000, [("TOAD HOLDERS", False, "FREE"), ("Public sale", True, "0.2 SOL")]),
    ("keys", 500, [("Public", True, "0.06 SOL"), ("Coop Troop Holders Discount", False, "0.03 SOL")])])
def test_every_kind_of_admission_is_read(name, supply, phases):
    launch = parse_launch(account(name))
    assert launch.supply == supply
    assert [(phase.name, phase.public, phase.price) for phase in launch.phases] == phases


@pytest.mark.parametrize("name", ["empty", "undated"])
def test_machine_without_a_date_is_not_a_launch(name):
    """Фаз ещё нет, или вместо даты число 200: ждать нечего."""
    assert parse_launch(account(name)) is None


def test_price_in_an_unknown_coin_is_left_out():
    """Сколько знаков у чужого токена, в счёте не сказано: число без этого обмануло бы."""
    data = account("usdc").replace(b58decode(USDC_MINT), bytes(range(32)))
    assert [phase.price for phase in parse_launch(data).phases] == ["FREE", None, None, None, "FREE"]


def test_number_instead_of_a_name_is_dropped():
    data = account("THE BEAVERS").replace(b"\x06\0\0\0Public", b"\x24\0\0\x00c988abc7-3f9b-4905-92bc-dfc906b5f3b7")
    assert parse_launch(data).phases[0].name == ""


def test_finished_mint_is_not_a_launch():
    supply = (1111).to_bytes(4, "little")
    assert parse_launch(account("THE BEAVERS").replace(supply + bytes(4), supply + supply, 1)) is None


@pytest.mark.parametrize("cut", [0, 40, 90, 200, 330])
def test_cut_account_is_not_a_launch(cut):
    assert parse_launch(account("THE BEAVERS")[:cut]) is None


def test_noise_instead_of_phases_is_not_a_launch():
    """Программа закрытая, раскладка может смениться: чужие байты не должны стать датой старта."""
    data = account("THE BEAVERS")
    assert parse_launch(data[:230] + bytes(range(256)) + data[486:]) is None


def test_supply_is_read_without_the_phases():
    assert supply_in(account("THE BEAVERS")) == 1111 and supply_in(account("empty")) == 2222
    assert supply_in(account("shrunk")) is None                 # выдано 20, а выпуск исправили на 1
    assert supply_in(b"\0" * 400) is None and supply_in(b"") is None


@pytest.fixture
async def pad(session):
    """Поддельная площадка: ответы по пути запроса."""
    replies = {f"/v1/collections/{BEAVERS['page']['collectionMint']}": BEAVERS["page"]}

    async def handle(request):
        body = replies.get(request.path)
        return web.json_response(body, status=200 if body is not None else 404)

    app = web.Application()
    app.router.add_get("/{tail:.*}", handle)
    server = TestServer(app)
    await server.start_server()
    client = LaunchMyNft(session, base_url=str(server.make_url("/v1/collections")))
    client.replies = replies
    yield client
    await server.close()


async def test_page_gives_the_link(pad):
    found = BEAVERS["page"]
    assert await pad.page(found["collectionMint"]) == Page(found["url"], "https://x.com/th3beaversnft", found["image"])


async def test_hidden_collection_has_no_page(pad):
    """VIBE и ещё двух будущих стартов из тринадцати на сайте нет, а в сети они есть."""
    assert await pad.page("hidden") is None


@pytest.mark.parametrize("change", [{"url": "https://evil.example/mint"}, {"url": None}])
async def test_foreign_link_is_not_taken(pad, change):
    mint = BEAVERS["page"]["collectionMint"]
    pad.replies[f"/v1/collections/{mint}"] = {**BEAVERS["page"], **change}
    assert await pad.page(mint) is None


async def test_strange_account_and_image_are_not_taken(pad):
    mint = BEAVERS["page"]["collectionMint"]
    pad.replies[f"/v1/collections/{mint}"] = {**BEAVERS["page"], "twitter": "a/../b", "image": "javascript:alert(1)"}
    assert await pad.page(mint) == Page(BEAVERS["page"]["url"], None, None)

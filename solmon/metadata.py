"""Файл метаданных коллекции: сайт проекта для кнопки «Минт» и картинка.

Адрес файла в счёт коллекции пишет её автор, поэтому монитор ходит только в известные хранилища и только по https:
иначе любой мог бы направить его на внутренний адрес сервера или узнать, где он стоит. Переадресация — там же.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

log = logging.getLogger("solmon.metadata")

HOSTS = ("arweave.net", "irys.xyz", "ipfs.io", "pinata.cloud", "mypinata.cloud", "nftstorage.link", "w3s.link",
         "dweb.link", "myfilebase.com", "4everland.io", "quicknode-ipfs.com", "shdw-drive.genesysgo.net", "pinit.io")
# Общий хостинг ничего не говорит о проекте. Любой другой домен с метаданными — это сервер самого проекта.
_FACELESS = ("amazonaws.com", "googleapis.com", "cloudfront.net", "githubusercontent.com", "github.io", "pinit.io",
             "supabase.co", "r2.dev", "digitaloceanspaces.com", "vercel.app", "netlify.app", "workers.dev")
_SERVICE = ("api.", "meta.", "metadata.", "cdn.", "static.", "assets.", "nft.", "www.")
SIZE_MAX = 200_000
HOPS_MAX = 3


@dataclass(frozen=True)
class Metadata:
    site: str | None = None
    image: str | None = None


def web_address(uri: str) -> str | None:
    if uri.startswith("ipfs://") and len(uri) > 7:
        return "https://ipfs.io/ipfs/" + uri[7:].removeprefix("ipfs/")
    if uri.startswith("ar://") and len(uri) > 5:
        return "https://arweave.net/" + uri[5:]
    return uri if uri.startswith(("https://", "http://")) else None


class MetadataReader:
    def __init__(self, session: aiohttp.ClientSession, *, hosts: tuple[str, ...] = HOSTS,
                 schemes: tuple[str, ...] = ("https",), timeout_sec: float = 8):
        self._session, self._hosts, self._schemes = session, hosts, schemes
        self._timeout = aiohttp.ClientTimeout(total=timeout_sec)

    async def read(self, uri: str) -> Metadata | None:
        address = web_address(uri)
        if address is not None and not self._allowed(address):
            site = _project_site(address)
            return Metadata(site=site) if site else None
        for _ in range(HOPS_MAX):
            if address is None or not self._allowed(address):
                return None
            try:
                async with self._session.get(address, timeout=self._timeout, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        address = urljoin(address, response.headers.get("Location", ""))
                        continue
                    if response.status != 200:
                        return None
                    raw = await response.content.read(SIZE_MAX + 1)
                    while len(raw) <= SIZE_MAX and (more := await response.content.read(SIZE_MAX + 1 - len(raw))):
                        raw += more
            except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                log.debug("метаданные не прочитаны: %s", type(exc).__name__)
                return None
            return _metadata(raw) if len(raw) <= SIZE_MAX else None
        return None

    def _allowed(self, address: str) -> bool:
        try:
            parts = urlsplit(address)
            host = (parts.hostname or "").rstrip(".")
        except ValueError:
            return False
        return parts.scheme in self._schemes and any(host == name or host.endswith(f".{name}") for name in self._hosts)


def _project_site(address: str) -> str | None:
    try:
        parts = urlsplit(address)
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return None
    if parts.scheme != "https" or "." not in host or host.rpartition(".")[2].isdigit() \
            or any(host == name or host.endswith(f".{name}") for name in _FACELESS):
        return None
    short = next((host[len(prefix):] for prefix in _SERVICE if host.startswith(prefix)), host)
    return f"https://{short if '.' in short else host}"


def _metadata(raw: bytes) -> Metadata | None:
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    if not isinstance(body, dict):
        return None
    names = ("external_url", "external_link", "externalUrl")
    site = next((web_url(body.get(name)) for name in names if body.get(name)), None)
    found = Metadata(site=site, image=web_url(body.get("image")))
    return found if found.site or found.image else None


def web_url(value: Any) -> str | None:
    """Адрес, который примет Discord: на кривой он отвечает отказом, и вместе с картинкой или кнопкой пропала бы карточка."""
    if not isinstance(value, str) or len(value) > 500 or not value.isprintable() or " " in value:
        return None
    try:
        parts = urlsplit(value)
        return value if parts.scheme in ("https", "http") and "." in (parts.hostname or "") else None
    except ValueError:
        return None

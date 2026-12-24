"""Что видно в байткоде программы до её первой транзакции.

Строки логов и ошибок лежат в байткоде как есть. У AIRC-20 готовый текст минта, лимит и сайт проекта были в сети с
деплоя 21.12.2026 14:22 UTC — за 23 часа до первого публичного минта. Замер по 3 090 программам, задеплоенным за 21
сутки: текст с "op" и "tick" есть ровно в одной, в AIRC-20.

Заодно видно, для людей ли программа: Anchor подписывает каждую инструкцию именем, а арбитражные боты, от которых и
идёт почти вся активность новых программ, имён не держат.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from monitor.inscriptions import parse_inscription
from solmon.base58 import b58decode

PROGRAMDATA_HEADER = 45                 # u32 вид, u64 слот деплоя, Option<Pubkey> ключ обновления; дальше ELF
CORE = "CoREENxT6tW1HoK8ypY1SxRMZTcVPm7R94rH4PZNhX7d"
KNOWN_PROGRAMS = {
    "core": CORE,
    "token_metadata": "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s",
    "bubblegum": "BGUMAp9Gq7iTEuizy4pqaxsTyUCBK68MDfK752saRPUY",
    "pump": "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P",
    "pumpswap": "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA",
    "raydium": "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8",
}
_KEYS = {name: b58decode(address) for name, address in KNOWN_PROGRAMS.items()}

_WHOLE = re.compile(rb'\{[^{}\x00-\x1f]{0,400}?"op"\s*:\s*"mint"[^{}\x00-\x1f]{0,400}?\}')
_PROTOCOL = re.compile(rb'"p"\s*:\s*"([A-Za-z0-9][A-Za-z0-9._-]{1,23})"\s*,\s*"op"\s*:\s*"(?:mint|deploy|transfer)"')
# Строки в байткоде склеены: сразу за именем инструкции может начинаться следующая или вовсе чужой текст.
_INSTRUCTION = re.compile(rb"Instruction: ([A-Z][A-Za-z0-9]{1,47}?)(?=Instruction: |[^A-Za-z0-9]|$)")
_GLUED = re.compile(r"(?<=[a-z0-9])(?:PermissionDenied|AddrNotAvailable|NotFound)[A-Za-z0-9]*$")
_SUPPLY = re.compile(rb"(?i)\b(\d{1,3}(?:,\d{3})+|\d{3,9})\s+(?:inscriptions|nfts)\b")
_ZONES = (rb"com|io|xyz|fun|app|net|org|gg|art|ai|trade|finance|fi|live|world|games|tech|site|club|market|network|pro"
          rb"|me|cc|lol|wtf|meme|nft")
_DOMAIN = re.compile(rb"(?<![\w./@-])(?:https?://)?((?:[a-z0-9][a-z0-9-]*\.)+(?:" + _ZONES + rb"))(?![\w-]|\.[a-z])")
# Чужие сайты в каждом втором байткоде: библиотеки, хранилища, соцсети. Проект они не называют.
_NOT_PROJECT = ("github.com", "docs.rs", "crates.io", "rust-lang.org", "solana.com", "anchor-lang.com", "metaplex.com",
                "w3.org", "arweave.net", "ipfs.io", "irys.xyz", "pinata.cloud", "twitter.com", "x.com", "t.me",
                "telegram.me", "discord.gg", "discord.com", "youtube.com", "example.com")
_DOMAINS_MAX = 3
_SOURCE = re.compile(rb"\bprograms/([a-z0-9][a-z0-9_-]{1,39})/src/")
_LIBRARIES = ("mpl-", "spl-", "token", "system", "anchor", "associated", "bubblegum", "candy-")


@dataclass(frozen=True)
class Fingerprint:
    size: int
    name: str | None = None                 # имя крейта из пути исходника
    protocol: str | None = None             # «airc-20»: есть — программа пишет инскрипции
    tick: str | None = None                 # None — тикер подставляется при вызове
    amount: str | None = None
    supply: int | None = None               # из текста ошибки «All 21,000 inscriptions are minted»
    instructions: tuple[str, ...] = ()      # имена Anchor без служебных Idl*
    domains: tuple[str, ...] = ()
    calls: frozenset[str] = frozenset()     # чьи ключи зашиты в код: core, pump …


def fingerprint(code: bytes) -> Fingerprint:
    protocol, tick, amount = _inscription(code)
    supply = _SUPPLY.search(code)
    paths = (match[1].decode() for match in _SOURCE.finditer(code))
    return Fingerprint(size=len(code), name=next((path for path in paths if not path.startswith(_LIBRARIES)), None),
                       protocol=protocol, tick=tick, amount=amount,
                       supply=int(supply[1].replace(b",", b"")) if supply else None, instructions=_instructions(code),
                       domains=_domains(code), calls=frozenset(key for key, raw in _KEYS.items() if raw in code))


def _inscription(code: bytes) -> tuple[str | None, str | None, str | None]:
    for match in _WHOLE.finditer(code):
        ins = parse_inscription("data:," + match[0].decode("latin1"))
        if ins is not None:
            return ins.protocol, ins.tick, ins.amt
    template = _PROTOCOL.search(code)
    return (template[1].decode().lower(), None, None) if template else (None, None, None)


def _instructions(code: bytes) -> tuple[str, ...]:
    names = (_GLUED.sub("", match[1].decode()) for match in _INSTRUCTION.finditer(code))
    return tuple(dict.fromkeys(name for name in names if name and not name.startswith("Idl")))


def _domains(code: bytes) -> tuple[str, ...]:
    found: dict[str, None] = {}
    for match in _DOMAIN.finditer(code):
        host = match[1].decode().removeprefix("www.")
        if not any(host == site or host.endswith(f".{site}") for site in _NOT_PROJECT):
            found[host] = None
    return tuple(found)[:_DOMAINS_MAX]

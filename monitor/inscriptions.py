"""Инскрипции в calldata: текст «data:<тип>,<данные>» в транзакции (ethscriptions, eqc-20 и подобные).

Минт такого токена — не вызов контракта, а транзакция (обычно самому себе) с JSON в calldata, например
data:,{"p":"eqc-20","op":"mint","tick":"QNTM","amt":"1000"}. Балансы считает внешний индексер: в сети нет ни
контракта, ни логов, поэтому сигналы по контрактам такую волну не видят (EQC-20 QNTM, 2026-12-07).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.parse import unquote

NAME_MAX = 24           # протокол и тикер
VALUE_MAX = 32          # amt, max, lim
FIELDS_MAX = 12         # имён полей JSON в сообщении


def _clean(value: str, limit: int) -> str:
    """Только буквы, цифры и «-.$»: тикер пишет кто угодно, а в сообщение не должны пройти разметка, ссылки,
    упоминания и управляющие символы (в том числе разворот строки U+202E)."""
    return "".join(ch for ch in value if ch.isalnum() or ch in "-.$")[:limit]


def _tick(value: str) -> str:
    """Тикер для показа и ключа. Если от него ничего не осталось (эмодзи), — hex его байт: иначе все такие тикеры
    слились бы в одну волну."""
    return _clean(value, NAME_MAX) or "0x" + value.encode("utf-8", errors="replace").hex()[:16]


def _value(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    return _clean(str(value), VALUE_MAX) or None


@dataclass(frozen=True)
class Inscription:
    protocol: str               # «eqc-20»: очищенный, в нижнем регистре
    op: str                     # mint | deploy | transfer …, в нижнем регистре
    tick: str                   # «QNTM»: очищенный, регистр как в calldata
    amt: str | None = None
    max: str | None = None
    lim: str | None = None
    fields: tuple[str, ...] = ()        # имена полей JSON по порядку: anchor и qnonce выдают майнинг (PoW)

    @property
    def key(self) -> str:
        """Ключ волны. Регистр тикера не различается, как и в BRC-20."""
        return f"{self.protocol}:{self.tick.lower()}"


def parse_inscription(text: str | None) -> Inscription | None:
    """Токен-инскрипция из текста calldata: JSON с полями p, op и tick. Картинки, произвольный текст и base64 — None:
    тип данных не смотрится, base64 и так не начинается с «{»."""
    if not text or not text.startswith("data:"):
        return None
    payload = text[len("data:"):].partition(",")[2].strip()     # без запятой — пусто, и дальше None
    if not payload.startswith("{"):
        payload = unquote(payload).strip()      # RFC 2397 допускает процентное кодирование
        if not payload.startswith("{"):
            return None
    try:
        obj = json.loads(payload)
    except (ValueError, RecursionError):        # RecursionError — «[[[[…» в чужом calldata
        return None
    if not isinstance(obj, dict):
        return None
    p, op, tick = obj.get("p"), obj.get("op"), obj.get("tick")
    if not (isinstance(p, str) and isinstance(op, str) and isinstance(tick, str)) or not tick.strip():
        return None
    protocol = _clean(p, NAME_MAX).lower()
    action = _clean(op, NAME_MAX).lower()
    if not protocol or not action:
        return None
    fields = tuple(name for name in (_clean(str(k), NAME_MAX) for k in list(obj)[:FIELDS_MAX]) if name)
    return Inscription(protocol=protocol, op=action, tick=_tick(tick), amt=_value(obj.get("amt")),
                       max=_value(obj.get("max")), lim=_value(obj.get("lim")), fields=fields)

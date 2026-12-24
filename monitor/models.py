"""Общие модели данных. Alert — единственный объект, который проходит через dedup, обогащение и все каналы."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any
from uuid import uuid4


@dataclass(frozen=True)
class Span:
    """Кусок строки карточки: текст, при url — ссылка."""

    text: str
    url: str | None = None
    bold: bool = False


@dataclass
class Card:
    """Короткий вид алерта для Discord: что случилось, сколько, почём и кнопки.

    Подробности — хэши, метрика, окна, разбор — остаются в Alert.details: их показывает страница монитора. Собирают
    карточку функции monitor/alerts/cards.py, а markdown, лимиты и кнопку «Контракт» добавляет канал.
    """

    kind: str                                               # «минт NFT», «газ» — в строке над карточкой
    title: str
    url: str | None = None                                  # куда ведёт заголовок; None — на контракт
    lines: list[tuple[Span, ...]] = field(default_factory=list)
    numbers: dict[str, str] = field(default_factory=dict)   # короткие величины в ряд: Минт, Floor, Объём
    buttons: dict[str, str] = field(default_factory=dict)   # подпись → URL
    address: str | None = None                              # чья кнопка «Контракт»; None — контракта алерта
    address_label: str = "Контракт"
    tx: str | None = None                                   # кнопка «Транзакция» — где контракт события не объясняет
    # О чём карточка: повтор по тому же предмету правит прежнее сообщение, а не шлёт новое. None — контракт алерта.
    subject: str | None = None
    # Веха события (минт почти разобрали, газ вырос в пять раз). Выросла — это новость, и сообщение приходит новое.
    stage: int = 0

    def text(self) -> list[str]:
        return ["".join(span.text for span in line) for line in self.lines]

    def as_dict(self) -> dict[str, Any]:
        """Для записи в alerts: сообщение в канале потом правится на месте, а что в нём стояло, помнит база."""
        return {"kind": self.kind, "title": self.title, "lines": self.text(), "numbers": self.numbers,
                "stage": self.stage}


@dataclass
class Alert:
    chain: str
    signal: str
    contract: str                      # lowercase-адрес контракта
    bucket_start: int                  # unix, начало бакета
    metric: str = ""                   # название метрики: unique_tx, unique_minters, liquidity_eth ...
    value: float = 0.0
    mean: float | None = None          # None — сигнал без baseline (например new_pool)
    std: float | None = None
    z: float | None = None
    bucket_seconds: int = 300
    tx_hashes: list[str] = field(default_factory=list)
    flags: dict[str, str] = field(default_factory=dict)     # verified=yes, age=3d ...
    details: dict[str, str] = field(default_factory=dict)   # дополнительные строки: топ topic0, name/symbol ...
    contract_label: str | None = None                       # человекочитаемое имя контракта, если известно
    repeat: int = 1                                         # который раз этот ключ срабатывает за окно повторов
    window_start: int | None = None                         # начало окна сигнала (время блокчейна), если оно своё
    image_url: str | None = None                            # превью коллекции для embed
    block: int | None = None                                # блок, о котором сигнал (S11: блок спайка)
    headline: str | None = None                             # причина одной строкой — уходит в заголовок
    # Ссылки на рынок: подпись → URL (OpenSea, X, DexScreener). Отдельно от details, потому что ссылка должна
    # остаться ссылкой: в Telegram это <a>, в Discord — [подпись](url), и markdown-экранирование её не трогает.
    links: dict[str, str] = field(default_factory=dict)
    # S14: полный состав кошельков. В текст не идёт — по нему детектор и после перезапуска знает, кого уже называл.
    wallets: list[str] = field(default_factory=list)
    card: Card | None = None                                # короткий вид для Discord; None — соберётся из полей выше
    # Числа, посчитанные при обнаружении и нужные карточке при обогащении. В текст и в базу не идут.
    facts: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid4().hex)
    created_at: int = field(default_factory=lambda: int(time.time()))

    @property
    def key(self) -> tuple[str, str, str]:
        """Ключ dedup/cooldown."""
        return (self.chain, self.contract, self.signal)

    @property
    def title(self) -> str:
        base = f"[{self.chain}] {self.signal}"
        if self.headline:
            # Причина в заголовке: по нему решают, открывать ли сообщение, не читая тело.
            base += f" · {self.headline}"
        # Повтор выносится в заголовок, а не в детали: повторяющаяся массовая активность — это то, что нужно
        # заметить с первого взгляда, а не вычитать из строк под метрикой.
        return base if self.repeat <= 1 else f"{base} · повтор ×{self.repeat}"

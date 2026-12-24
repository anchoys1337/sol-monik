"""Что известно о программе: когда задеплоена и что видно в её байткоде."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Collection

from monitor.mint_progress import duration


@dataclass(frozen=True)
class ProgramInfo:
    programdata: str                    # счёт с байткодом
    program: str                        # адрес, который вызывают
    deploy_slot: int                    # последний деплой: у обновлённой программы — обновление
    deploy_ts: int
    first_ts: int | None = None         # первый деплой; None — ещё не выясняли
    name: str | None = None
    protocol: str | None = None
    tick: str | None = None
    amount: str | None = None
    supply: int | None = None
    instructions: tuple[str, ...] = ()
    domains: tuple[str, ...] = ()
    calls: frozenset[str] = frozenset()
    authority: str | None = None        # кто может обновить программу; None — никто или ещё не прочитано

    @property
    def ticker(self) -> str | None:
        """По нему узнают копию. Регистр не важен, как и у волн: AIRC и airc для человека — одно и то же."""
        return f"{self.protocol}:{self.tick.lower()}" if self.protocol and self.tick else None


def refusal(info: ProgramInfo, now: int, *, max_age_days: float, ignore_calls: Collection[str]) -> str | None:
    """Почему всплеск этой программы не нужен, если это видно без запросов. None — надо проверять.

    Безымянные: за 11 часов 21–22.12.2026 толпа была у 14 новых программ без имён инструкций, и все они — торговые
    маршруты, боты и разветвители переводов. Anchor, на котором пишут минты и игры, имена в байткод кладёт.
    """
    if info.first_ts is not None and now - info.first_ts > max_age_days * 86400:
        since = f": первый деплой {duration(now - info.first_ts)} назад" if info.first_ts else ""
        return f"программа не новая{since}"
    if not info.instructions:
        return "инструкции без имён: так пишут ботов, а не программы для людей"
    routes = sorted(info.calls & set(ignore_calls))
    return f"торговый маршрут: {', '.join(routes)}" if routes else None

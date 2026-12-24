"""Прогресс минта: полоса, прирост с прошлой засечки и срок словами."""

from __future__ import annotations

from dataclasses import dataclass


from monitor.store.mint_progress import MintProgress


BAR_CELLS = 10
# ▓ и ░ в шрифте Discord сливались в одну серую полосу (живой алерт Antares). Эмодзи одинаково читаются в Telegram и
# Discord — отдельной строкой под цифрами.
BAR_FILLED = "🟩"
BAR_EMPTY = "⬜"


@dataclass(frozen=True)
class MintProgressView:
    previous: MintProgress | None     # состояние до этой засечки; None — первая засечка
    now: int
    supply: int | None
    max_supply: int | None            # только настоящий лимит; «нет» и «не знаем» — None


# --- текст -----------------------------------------------------------------------------------------


def progress_bar(supply: int, max_supply: int) -> str:
    filled = min(BAR_CELLS, round(BAR_CELLS * supply / max_supply))
    if supply > 0 and filled == 0:
        filled = 1
    return BAR_FILLED * filled + BAR_EMPTY * (BAR_CELLS - filled)


def duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return "меньше минуты"
    if seconds < 3600:
        return f"{seconds // 60} мин"
    if seconds < 86400:
        hours, minutes = divmod(seconds // 60, 60)
        return f"{hours} ч" + (f" {minutes} мин" if minutes else "")
    days, rest = divmod(seconds, 86400)
    hours = rest // 3600
    return f"{days} дн" + (f" {hours} ч" if hours else "")




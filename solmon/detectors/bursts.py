"""Молодые программы в выборке блоков.

Читается каждый N-й блок, поэтому одно попадание — это примерно N транзакций. Точный счёт даёт отдельный запрос, а
здесь решается только, кого проверять: набралось min_hits попаданий за окно, в них хотя бы двое разных плательщиков или
получателей, и прошлая проверка была давно. Второе условие бесплатно отсеивает ботов одного кошелька — их среди
активных программ большинство.
"""

from __future__ import annotations

from collections import deque

from solmon.crowd import Trace, people_of

MIN_PEOPLE = 2


class ProgramBursts:
    def __init__(self, *, window_sec: int, min_hits: int, recheck_sec: int):
        self._window, self._min_hits, self._recheck = window_sec, min_hits, recheck_sec
        self._hits: dict[str, deque[tuple[int, Trace]]] = {}
        self._checked: dict[str, int] = {}

    def observe(self, ts: int, program: str, hit: Trace) -> None:
        self._hits.setdefault(program, deque()).append((ts, hit))

    def suspects(self, now: int) -> list[str]:
        """Кого пора проверить, самые активные первыми. Отданная программа считается проверенной."""
        for program in list(self._hits):
            hits = self._hits[program]
            while hits and hits[0][0] <= now - self._window:
                hits.popleft()
            if not hits:
                del self._hits[program]
        self._checked = {p: at for p, at in self._checked.items() if now - at < self._recheck}
        ready = sorted((p for p in self._hits if p not in self._checked and self._is_suspect(p)),
                       key=lambda p: -len(self._hits[p]))
        self._checked.update((program, now) for program in ready)
        return ready

    def _is_suspect(self, program: str) -> bool:
        hits = self._hits[program]
        return len(hits) >= self._min_hits and max(people_of(hit for _, hit in hits)) >= MIN_PEOPLE

    def retry(self, program: str) -> None:
        """Проверка не состоялась (узел не ответил): при следующем случае — ещё раз."""
        self._checked.pop(program, None)

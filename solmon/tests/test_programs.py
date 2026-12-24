"""Какие программы не проверяются вовсе: старые, безымянные и торговые маршруты."""

from __future__ import annotations

import pytest

from solmon.programs import ProgramInfo, refusal

NOW = 1797980000
RULES = dict(max_age_days=14, ignore_calls=["pump", "raydium"])


def program(**changes):
    known = dict(programdata="pd", program="p", deploy_slot=1, deploy_ts=NOW - 86400, first_ts=NOW - 86400,
                 instructions=("Mint",))
    return ProgramInfo(**{**known, **changes})


def test_new_program_for_people_is_fine():
    assert refusal(program(), NOW, **RULES) is None
    assert refusal(program(first_ts=None), NOW, **RULES) is None        # возраст ещё не выяснен: решит запрос


@pytest.mark.parametrize("info,reason", [
    (program(first_ts=NOW - 40 * 86400), "программа не новая: первый деплой 40 дн назад"),
    (program(first_ts=0), "программа не новая"),
    (program(instructions=()), "инструкции без имён"),
    (program(calls=frozenset({"pump", "core"})), "торговый маршрут: pump"),
])
def test_refusal_says_why(info, reason):
    assert refusal(info, NOW, **RULES).startswith(reason)

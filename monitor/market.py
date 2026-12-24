"""Числа и суммы для карточек: три значащие цифры, без экспоненты."""

from __future__ import annotations

from decimal import Decimal


def compact(value: float) -> str:
    """143K, 10.2, 0.00085: трёх значащих цифр хватает, чтобы решить, смотреть или нет. Без экспоненты."""
    # Порог чуть ниже тысячи: 999 600 округляется до «1000K», а должно стать «1M».
    for suffix, size in (("T", 1e12), ("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(value) >= size * 0.9995:
            return f"{value / size:.3g}{suffix}"
    return format(Decimal(f"{value:.3g}").normalize(), "f")


def coin(value: float) -> str:
    """Сумма в монете без экспоненты: floor 8e-05 пишется как 0.00008. Шести значащих цифр для цены хватает."""
    return format(Decimal(f"{value:.6g}").normalize(), "f")




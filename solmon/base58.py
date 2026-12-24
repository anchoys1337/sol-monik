"""base58 Solana и проверка «адрес — кошелёк».

Адрес счёта, заведённого программой (PDA), нарочно подобран вне кривой ed25519: закрытого ключа у него нет. Кошелёк
человека на кривой всегда, поэтому по одному адресу видно, люди это или служебные счета.
"""

from __future__ import annotations

from functools import lru_cache

ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_INDEX = {ch: i for i, ch in enumerate(ALPHABET)}
_P = 2 ** 255 - 19
_D = -121665 * pow(121666, _P - 2, _P) % _P


def b58encode(raw: bytes) -> str:
    n, out = int.from_bytes(raw, "big"), []
    while n:
        n, rest = divmod(n, 58)
        out.append(ALPHABET[rest])
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + "".join(reversed(out))


def b58decode(text: str) -> bytes:
    n = 0
    for ch in text:
        value = _INDEX.get(ch)
        if value is None:
            raise ValueError(f"не base58: {ch!r}")
        n = n * 58 + value
    return b"\0" * (len(text) - len(text.lstrip("1"))) + n.to_bytes((n.bit_length() + 7) // 8, "big")


def is_address(value: object) -> bool:
    if not isinstance(value, str) or not 32 <= len(value) <= 44:
        return False
    try:
        return len(b58decode(value)) == 32
    except ValueError:
        return False


@lru_cache(maxsize=100_000)
def is_wallet(address: str) -> bool:
    """Точка на кривой ed25519. Возведение в степень стоит ~0.1 мс, а адреса в потоке повторяются — отсюда кэш."""
    if not is_address(address):
        return False
    y = int.from_bytes(b58decode(address), "little") & ((1 << 255) - 1)     # старший бит — знак x
    if y >= _P:
        return False
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    return x2 == 0 or pow(x2, (_P - 1) // 2, _P) == 1

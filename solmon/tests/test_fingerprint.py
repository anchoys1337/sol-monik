"""Что видно в байткоде программы ещё до первой транзакции."""

from __future__ import annotations

import gzip

import pytest

from solmon.base58 import b58decode
from solmon.fingerprint import CORE, PROGRAMDATA_HEADER, fingerprint
from solmon.tests.conftest import FIXTURES


@pytest.fixture(scope="module")
def airc() -> bytes:
    """Начало настоящего байткода AIRC-20: в нём лежат все строки программы."""
    return gzip.decompress((FIXTURES / "airc_bytecode.bin.gz").read_bytes())


def test_inscription_text_is_found_a_day_before_the_first_mint(airc):
    print_ = fingerprint(airc)
    assert (print_.protocol, print_.tick, print_.amount) == ("airc-20", "airc", "1000")


def test_supply_is_read_from_the_error_texts(airc):
    """«All 21,000 inscriptions are minted»: другого следа лимита в программе нет."""
    assert fingerprint(airc).supply == 21_000


@pytest.mark.parametrize("text,supply", [(b"max 10000 NFTs per tree", 10_000), (b"at most 5 inscriptions", None),
                                         (b"inscriptions are minted", None)])
def test_supply_needs_a_real_number(text, supply):
    assert fingerprint(text).supply == supply


def test_project_site_is_read_from_the_strings(airc):
    assert fingerprint(airc).domains == ("airc20.com",)


def test_crate_name_is_read_from_the_source_path(airc):
    """«programs/airc20/src/lib.rs» — путь исходника в тексте паники: другого имени у программы в сети нет."""
    assert fingerprint(airc).name == "airc20"


@pytest.mark.parametrize("text,name", [
    (b"programs/mpl-core/src/state.rs programs/looty_gg/src/lib.rs", "looty_gg"),       # Core — чужая библиотека
    (b"programs/token/src/x.rs", None), (b"src/lib.rs", None)])
def test_library_paths_are_not_the_name(text, name):
    assert fingerprint(text).name == name


def test_instruction_names_without_service_ones(airc):
    names = fingerprint(airc).instructions
    assert {"Mint", "OpenHolder", "List", "Delist"} <= set(names)
    assert not [n for n in names if n.startswith("Idl")]


def test_glued_strings_do_not_leak_into_names():
    """Компилятор кладёт строки подряд без разделителей: «Buy» и «PermissionDenied» — две разные."""
    code = b"Instruction: BuyPermissionDeniedAddrNotAvailable\0Instruction: MergeSignedInstruction: Mint\0"
    assert fingerprint(code).instructions == ("Buy", "MergeSigned", "Mint")


def test_template_without_ticker_still_names_the_protocol():
    """Тикер часто подставляется при вызове: в байткоде от него остаётся дырка."""
    code = b'\x00\x01{"p":"zkc-20","op":"mint","tick":"\x02\x00","amt":"'
    assert (fingerprint(code).protocol, fingerprint(code).tick) == ("zkc-20", None)


def test_transfer_template_alone_is_enough():
    assert fingerprint(b'{"p":"abc-20","op":"transfer","tick":"abc","amt":"').protocol == "abc-20"


@pytest.mark.parametrize("code", [b"", b"\0" * 500, b'{"op":"swap","amount":1}', b'{"p":"x"}', b'"p": the price "op": operator'])
def test_ordinary_program_has_no_inscription(code):
    assert fingerprint(code).protocol is None


def test_known_program_key_inside_the_code():
    code = b"\x07" * 40 + b58decode(CORE) + b"\x07" * 40
    assert fingerprint(code).calls == frozenset({"core"})
    assert fingerprint(b"\x07" * 200).calls == frozenset()


@pytest.mark.parametrize("text,expected", [
    (b"see https://github.com/coral-xyz/anchor and https://docs.rs/foo", ()),           # библиотеки, а не проект
    (b"project_url\0https://www.cool-mint.xyz/launch\0contacts\0x.com/coolmint", ("cool-mint.xyz",)),
    (b"programs/airc20/src/lib.rs src/state.rs Vec.io foo.so", ()),                     # пути и имена файлов
    (b"visit mint.example.io or other.fun", ("mint.example.io", "other.fun")),
])
def test_domains(text, expected):
    assert fingerprint(text).domains == expected


def test_header_length_is_that_of_the_loader():
    """ProgramData = 4 байта вида + 8 слота + 1 признак + 32 ключа; дальше идёт сам ELF."""
    assert PROGRAMDATA_HEADER == 45

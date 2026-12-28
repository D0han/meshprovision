"""Reading, checking and attributing LoRaOTA seed packages (an untrusted file)."""

from __future__ import annotations

import copy
import io
import os
import struct
import zipfile
import zlib
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from meshprovision import ota_package
from meshprovision.crypto.known_bad_keys import SMALL_ORDER_POINTS
from meshprovision.crypto.xeddsa import verify_xeddsa
from meshprovision.errors import ExitCode, OtaPackageError
from meshprovision.ota_package import find_signer, load_package, parse_package
from tests.unit.ota_package_fixtures import (
    MAGIC,
    build_image,
    build_parts,
    build_seed,
    crc16,
    curve_public,
    sign,
    zip_stored,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.unit

_SEED = b"\x11" * 32
_OTHER = b"\x22" * 32
_P = 2**255 - 19


# --- the signature ---------------------------------------------------------


@pytest.mark.parametrize("seed", [bytes([n]) * 32 for n in range(1, 9)])
def test_a_signature_verifies_under_its_own_key_only(seed: bytes) -> None:
    public = X25519PrivateKey.from_private_bytes(seed).public_key().public_bytes_raw()
    signature = sign(seed, b"message")

    assert curve_public(seed) == public
    assert verify_xeddsa(public, b"message", signature)
    assert not verify_xeddsa(public, b"messagf", signature)
    assert not verify_xeddsa(curve_public(b"\x77" * 32), b"message", signature)


@pytest.mark.parametrize("position", [0, 31, 32, 63])
def test_a_changed_signature_does_not_verify(position: int) -> None:
    signature = bytearray(sign(_SEED, b"message"))
    signature[position] ^= 1

    assert not verify_xeddsa(curve_public(_SEED), b"message", bytes(signature))


def test_the_unused_top_bit_of_a_public_key_is_ignored() -> None:
    public = curve_public(_SEED)
    marked = public[:-1] + bytes([public[-1] | 0x80])

    assert verify_xeddsa(marked, b"message", sign(_SEED, b"message"))


@pytest.mark.parametrize("length", [0, 63, 65])
def test_a_signature_of_another_length_is_not_valid(length: int) -> None:
    signature = (sign(_SEED, b"message") + b"\x00")[:length]

    assert not verify_xeddsa(curve_public(_SEED), b"message", signature)


@pytest.mark.parametrize("public", [b"", b"\x09" * 31, b"\x09" * 33])
def test_a_key_of_another_length_signs_nothing(public: bytes) -> None:
    assert not verify_xeddsa(public, b"message", sign(_SEED, b"message"))


def test_a_non_canonical_key_signs_nothing() -> None:
    # p + 9 is the base point again, whose scalar is 1 (or -1: the sign bit is 0).
    message = b"message"
    nine = (9).to_bytes(32, "little")
    signature = _sign_with_scalar_one(message)

    assert verify_xeddsa(nine, message, signature)
    assert not verify_xeddsa((_P + 9).to_bytes(32, "little"), message, signature)


def _sign_with_scalar_one(message: bytes) -> bytes:
    """Sign as the holder of public key 9, the base point: R = B, S = 1 + h."""
    import hashlib

    base = (4 * pow(5, -1, _P) % _P).to_bytes(32, "little")
    order = 2**252 + 27742317777372353535851937790883648493
    h = int.from_bytes(hashlib.sha512(base + base + message).digest(), "little") % order
    return base + ((1 + h) % order).to_bytes(32, "little")


@pytest.mark.parametrize("public", SMALL_ORDER_POINTS)
def test_a_small_order_key_signs_nothing(public: bytes) -> None:
    # R = identity and S = 0 is a "signature" of any message under the identity key.
    identity = (1).to_bytes(32, "little")

    assert not any(verify_xeddsa(public, bytes([n]), identity + bytes(32)) for n in range(16))


# --- a good package --------------------------------------------------------


def test_a_package_is_read_whole() -> None:
    raw = build_seed(_SEED)

    package = parse_package(raw)

    assert package.manifest == bytes(range(192))
    assert [name.rpartition(".")[2] for name in package.members] == ["json", "dat", "bin"]
    assert package.image_size == len(build_image(_SEED))
    assert find_signer(package, [curve_public(_OTHER), curve_public(_SEED)]) == curve_public(_SEED)
    assert find_signer(package, [curve_public(_OTHER)]) is None
    assert find_signer(package, []) is None


def test_a_signer_is_found_under_a_key_with_its_unused_top_bit_set() -> None:
    public = curve_public(_SEED)
    marked = public[:-1] + bytes([public[-1] | 0x80])

    assert find_signer(parse_package(build_seed(_SEED)), [marked]) == public


def test_a_deflated_package_is_read_too() -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in build_parts(build_image(_SEED)).files():
            archive.writestr(name, data)

    assert parse_package(buffer.getvalue()).manifest == bytes(range(192))


def test_the_crc16_is_the_one_of_the_signing_script() -> None:
    # The package's CRC16 comes from the port of the script; the check uses another function.
    assert crc16(b"123456789") == 0x29B1
    parse_package(build_seed(_SEED))


# --- refusals --------------------------------------------------------------


def _refusal(raw: bytes) -> str:
    with pytest.raises(OtaPackageError) as caught:
        parse_package(raw)
    assert caught.value.exit_code == ExitCode.CONFIG
    return caught.value.message


def _with_image(image: bytes) -> bytes:
    return build_parts(image).zipped()


def _flip(data: bytes, position: int) -> bytes:
    changed = bytearray(data)
    changed[position] ^= 1
    return bytes(changed)


def test_a_wrong_firmware_crc16_is_damage() -> None:
    parts = build_parts(build_image(_SEED))

    assert "CRC16" in _refusal(replace(parts, image=_flip(parts.image, 5)).zipped())


def test_a_wrong_crc16_in_the_manifest_json_is_damage() -> None:
    parts = build_parts(build_image(_SEED))
    document = copy.deepcopy(parts.document)
    document["manifest"]["application"]["init_packet_data"]["firmware_crc16"] ^= 1

    assert "states another CRC16" in _refusal(replace(parts, document=document).zipped())


@pytest.mark.parametrize("from_end", [1, 4, 5, 68, 69, 200, 270])
def test_a_wrong_metadata_crc32_is_damage(from_end: int) -> None:
    image = build_image(_SEED)

    assert "CRC32" in _refusal(_with_image(_flip(image, len(image) - from_end)))


def test_a_cut_metadata_block_is_damage() -> None:
    assert "CRC32" in _refusal(_with_image(build_image(_SEED)[:-1]))


def test_a_cut_metadata_crc32_is_damage_also_when_the_cut_byte_is_zero() -> None:
    images = (build_image(None, manifest=struct.pack("<I", n) * 48) for n in range(5000))
    image = next(image for image in images if image.endswith(b"\x00"))

    parse_package(_with_image(image))
    assert "CRC32" in _refusal(_with_image(image[:-1]))


def test_firmware_without_a_signed_manifest_is_no_seed_package() -> None:
    message = _refusal(_with_image(build_image(_SEED).replace(MAGIC, b"none")))

    assert "has no signed manifest" in message


def test_two_signed_manifests_are_refused() -> None:
    image = build_image(_SEED) + build_image(_OTHER)

    assert "more than one" in _refusal(_with_image(image))


def _edit(change: Callable[[dict[str, Any]], object]) -> bytes:
    parts = build_parts(build_image(_SEED))
    document = copy.deepcopy(parts.document)
    change(document["manifest"])
    return replace(parts, document=document).zipped()


@pytest.mark.parametrize(
    ("change", "said"),
    [
        (lambda m: m.update(bootloader={}), "something other than the firmware"),
        (lambda m: m.update(softdevice_bootloader={}), "something other than the firmware"),
        (lambda m: m.pop("application"), "not that of a firmware update"),
        (lambda m: m.update(application=[]), "not that of a firmware update"),
        (lambda m: m["application"].update(bin_file=7), "not that of a firmware update"),
        (lambda m: m["application"].update(dat_file=["x"]), "not that of a firmware update"),
        (lambda m: m["application"].update(bin_file="other.bin"), "names other files"),
        (
            lambda m: m["application"].update(
                bin_file=m["application"]["dat_file"], dat_file=m["application"]["bin_file"]
            ),
            "names other files",
        ),
    ],
)
def test_an_unexpected_manifest_json_is_refused(
    change: Callable[[dict[str, Any]], object], said: str
) -> None:
    assert said in _refusal(_edit(change))


@pytest.mark.parametrize(
    "text", [b"", b"\xff", b"[]", b"7", b"[" * 60_000, b"9" * 60_000], ids=range(6)
)
def test_a_manifest_json_that_is_not_json_is_refused(text: bytes) -> None:
    files = build_parts(build_image(_SEED)).files()

    assert "not that of a firmware update" in _refusal(
        zip_stored([("manifest.json", text), *files[1:]])
    )


@pytest.mark.parametrize("init", [b"", b"\x00" * 9, b"\x00" * 13, b"\x00" * 14, b"\xff" * 14])
def test_an_unknown_init_packet_is_refused(init: bytes) -> None:
    parts = build_parts(build_image(_SEED))

    assert "init packet" in _refusal(replace(parts, init=init).zipped())


def test_an_init_packet_may_name_several_softdevices() -> None:
    parts = build_parts(build_image(_SEED))
    head = struct.pack("<HHIHHH", 0x52, 0xFFFF, 0xFFFFFFFF, 2, 0xB6, 0xB7)

    parse_package(replace(parts, init=head + parts.init[-2:]).zipped())


# --- the untrusted ZIP -----------------------------------------------------


@pytest.mark.parametrize("raw", [b"", b"PK", b"PK\x03\x04", b"not a zip" * 100])
def test_something_else_is_no_package(raw: bytes) -> None:
    assert "not a plain ZIP" in _refusal(raw)


def test_data_before_or_after_the_zip_is_refused() -> None:
    raw = build_seed(_SEED)

    assert "not a plain ZIP" in _refusal(b"#!/bin/sh\n" + raw)
    assert "not a plain ZIP" in _refusal(raw + b"\n")


def test_another_number_of_files_is_refused() -> None:
    files = build_parts(build_image(_SEED)).files()

    assert "holds 4 files" in _refusal(zip_stored([*files, ("extra.txt", b"")]))
    assert "holds 2 files" in _refusal(zip_stored(files[:2]))
    assert "holds 3 files" in _refusal(zip_stored([*files[:2], files[1]]))
    assert "holds 4 files" in _refusal(zip_stored([*files, files[2]]))


def test_a_zip_without_manifest_json_is_refused() -> None:
    files = build_parts(build_image(_SEED)).files()

    assert "no manifest.json" in _refusal(zip_stored([("other.json", b"{}"), *files[1:]]))


@pytest.mark.parametrize("name", ["../x.bin", "/etc/x.bin", "a\\x.bin", "x\x1b[2J.bin", "x" * 201])
def test_a_name_that_is_no_plain_file_name_is_refused(name: str) -> None:
    files = build_parts(build_image(_SEED)).files()

    message = _refusal(zip_stored([*files[:2], (name, files[2][1])]))

    assert "no plain file name" in message
    assert name not in message


def _patch_headers(raw: bytes, local_offset: int, central_offset: int, value: bytes) -> bytes:
    """Overwrite one field in every local and central file header."""
    changed = bytearray(raw)
    for signature, offset in ((b"PK\x03\x04", local_offset), (b"PK\x01\x02", central_offset)):
        start = raw.find(signature)
        while start >= 0:
            changed[start + offset : start + offset + len(value)] = value
            start = raw.find(signature, start + 1)
    return bytes(changed)


@pytest.mark.parametrize(
    ("local", "central", "value", "said"),
    [
        (6, 8, b"\x01\x00", "encrypted"),
        (6, 8, b"\x40\x00", "encrypted"),
        (4, 6, b"\x2d\x00", "ZIP64"),
        (8, 10, b"\x0c\x00", "compression"),
        (8, 10, b"\x0e\x00", "compression"),
        (8, 10, b"\x63\x00", "compression"),
    ],
    ids=["encrypted", "strong-encryption", "zip64", "bzip2", "lzma", "aes"],
)
def test_an_unusual_zip_feature_is_refused(
    local: int, central: int, value: bytes, said: str
) -> None:
    assert said in _refusal(_patch_headers(build_seed(_SEED), local, central, value))


def test_a_zip64_end_record_is_refused() -> None:
    raw = build_seed(_SEED)
    locator = b"PK\x06\x07" + bytes(16)

    assert "ZIP64" in _refusal(raw[:-22] + locator + raw[-22:])


def test_a_wrong_zip_crc32_is_refused() -> None:
    raw = build_seed(_SEED)
    position = raw.index(bytes(range(192)))

    assert "ZIP structure" in _refusal(_flip(raw, position))


def test_every_cut_or_changed_byte_of_the_headers_gives_a_clean_answer() -> None:
    raw = build_seed(_SEED)
    directory = raw.index(b"PK\x01\x02")
    for position in (*range(60), *range(directory, len(raw))):
        for value in (0x00, 0x7F, 0xFF):
            changed = raw[:position] + bytes([value]) + raw[position + 1 :]
            try:
                parse_package(changed)
            except OtaPackageError:
                continue
    for length in range(directory, len(raw)):
        _refusal(raw[:length])


def _deflated(image: bytes) -> bytes:
    buffer = io.BytesIO()
    files = build_parts(build_image(_SEED)).files()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in (*files[:2], (files[2][0], image)):
            archive.writestr(name, data)
    return buffer.getvalue()


def test_a_zip_bomb_is_refused_by_its_header_before_unpacking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = _deflated(bytes(64 * 1024 * 1024))
    assert len(raw) < 100_000
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda *_: pytest.fail("unpacked"))

    assert "too large" in _refusal(raw)


def test_a_zip_bomb_with_a_false_size_is_not_unpacked_beyond_it() -> None:
    raw = _deflated(bytes(64 * 1024 * 1024))
    size = struct.pack("<I", 64 * 1024 * 1024)
    assert raw.count(size) == 2

    assert "ZIP structure" in _refusal(raw.replace(size, struct.pack("<I", 5000)))


def test_a_file_shorter_than_its_header_says_is_refused() -> None:
    image = build_image(_SEED)
    raw = _deflated(image)
    size = struct.pack("<I", len(image))
    assert raw.count(size) == 2

    assert "size its header gives" in _refusal(raw.replace(size, struct.pack("<I", len(image) + 1)))


def test_a_large_manifest_json_is_refused() -> None:
    files = build_parts(build_image(_SEED)).files()

    assert "too large" in _refusal(zip_stored([("manifest.json", b" " * 65_537), *files[1:]]))


def test_an_image_full_of_magic_numbers_is_answered() -> None:
    assert "CRC32" in _refusal(_with_image(MAGIC * 50_000))


# --- the file --------------------------------------------------------------


def test_a_file_is_read_through_a_symbolic_link(tmp_path: Path) -> None:
    (tmp_path / "real.zip").write_bytes(build_seed(_SEED))
    link = tmp_path / "link.zip"
    link.symlink_to(tmp_path / "real.zip")

    assert load_package(link) == parse_package(build_seed(_SEED))


def test_a_path_that_is_no_readable_file_is_refused(tmp_path: Path) -> None:
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    loop = tmp_path / "loop"
    loop.symlink_to(loop)

    for path, said in (
        (fifo, "not a regular file"),
        (tmp_path, "not a regular file"),
        (loop, "could not be read"),
        (tmp_path / "missing.zip", "could not be read"),
    ):
        with pytest.raises(OtaPackageError, match=said) as caught:
            load_package(path)
        assert str(path) in caught.value.message


def test_a_file_over_the_limit_is_refused_and_one_at_it_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = build_seed(_SEED)
    path = tmp_path / "seed.zip"
    path.write_bytes(raw)

    monkeypatch.setattr(ota_package, "PACKAGE_MAX_BYTES", len(raw))
    load_package(path)
    monkeypatch.setattr(ota_package, "PACKAGE_MAX_BYTES", len(raw) - 1)
    with pytest.raises(OtaPackageError, match="is larger than"):
        load_package(path)


def test_a_refused_file_is_named_with_the_hint_kept(tmp_path: Path) -> None:
    path = tmp_path / "seed.zip"
    path.write_bytes(b"something")

    with pytest.raises(OtaPackageError) as caught:
        load_package(path)

    assert caught.value.message.startswith(f"{path}: is not a LoRaOTA seed package")
    assert caught.value.hint is not None


def test_the_fixture_block_has_the_layout_of_a_real_template() -> None:
    # A real template ends with this block of 276 bytes, its last 68 bytes still empty.
    block = build_image(_SEED)[-276:]

    assert block.startswith(MAGIC)
    assert zlib.crc32(block[:-4]) == int.from_bytes(block[-4:], "little")

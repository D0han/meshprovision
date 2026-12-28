"""Builds synthetic LoRaOTA seed packages, signed with throwaway keys.

A port of the site's public signing script, for the tests only: ``mesh``
itself never signs. The firmware image is invented filler, not real
firmware. The checksums and the curve arithmetic are written out here
rather than taken from the code under test.
"""

from __future__ import annotations

import binascii
import hashlib
import json
import struct
import zlib
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "MAGIC",
    "META_OFFSET",
    "SeedParts",
    "build_image",
    "build_parts",
    "build_seed",
    "crc16",
    "curve_public",
    "sign",
    "zip_stored",
]

_P: Final = 2**255 - 19
_Q: Final = 2**252 + 27742317777372353535851937790883648493
_D: Final = -121665 * pow(121666, -1, _P) % _P
_Point = tuple[int, int, int, int]

MAGIC: Final[bytes] = b"LOTM"
META_OFFSET: Final[int] = 4096
IMAGE_NAME: Final[str] = "firmware-example-tiny-router-2.8.4.2612262108"


def _base_point() -> _Point:
    y = 4 * pow(5, -1, _P) % _P
    xx = (y * y - 1) * pow(_D * y * y + 1, -1, _P) % _P
    x = pow(xx, (_P + 3) // 8, _P)
    if (x * x - xx) % _P:
        x = x * pow(2, (_P - 1) // 4, _P) % _P
    x = _P - x if x % 2 else x
    return x, y, 1, x * y % _P


def _add(first: _Point, second: _Point) -> _Point:
    x1, y1, z1, t1 = first
    x2, y2, z2, t2 = second
    a, b = (y1 - x1) * (y2 - x2) % _P, (y1 + x1) * (y2 + x2) % _P
    c, d = 2 * t1 * t2 * _D % _P, 2 * z1 * z2 % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return e * f % _P, g * h % _P, f * g % _P, e * h % _P


def _times(scalar: int, point: _Point) -> _Point:
    result: _Point = (0, 1, 1, 0)
    while scalar:
        if scalar & 1:
            result = _add(result, point)
        point = _add(point, point)
        scalar >>= 1
    return result


def _affine(point: _Point) -> tuple[int, int]:
    inverse = pow(point[2], -1, _P)
    return point[0] * inverse % _P, point[1] * inverse % _P


def _encode(point: _Point) -> bytes:
    x, y = _affine(point)
    return (y | (x & 1) << 255).to_bytes(32, "little")


def _scalar(seed: bytes) -> int:
    raw = bytearray(seed)
    raw[0] &= 0xF8
    raw[31] = raw[31] & 0x7F | 0x40
    return int.from_bytes(raw, "little")


def _hash(*parts: bytes) -> int:
    return int.from_bytes(hashlib.sha512(b"".join(parts)).digest(), "little") % _Q


def curve_public(seed: bytes) -> bytes:
    """Return the X25519 public key of a throwaway key."""
    _, y = _affine(_times(_scalar(seed), _base_point()))
    return ((1 + y) * pow(1 - y, -1, _P) % _P).to_bytes(32, "little")


def sign(seed: bytes, message: bytes) -> bytes:
    """Sign ``message`` as the site's script does, with a fixed nonce."""
    scalar = _scalar(seed)
    is_odd = _affine(_times(scalar, _base_point()))[0] & 1
    a = -scalar % _Q if is_odd else scalar % _Q
    public = _encode(_times(a, _base_point()))
    r = _hash(b"\xfe" + b"\xff" * 31, a.to_bytes(32, "little"), message, bytes(64))
    point = _encode(_times(r, _base_point()))
    return point + ((r + _hash(point, public, message) * a) % _Q).to_bytes(32, "little")


def crc16(data: bytes) -> int:
    """The DFU init packet's checksum, as the site's script computes it."""
    crc = 0xFFFF
    for byte in data:
        crc = crc >> 8 | crc << 8 & 0xFFFF
        crc ^= byte
        crc ^= (crc & 0xFF) >> 4
        crc ^= crc << 12 & 0xFFFF
        crc ^= (crc & 0xFF) << 5 & 0xFFFF
    return crc


def zip_stored(files: list[tuple[str, bytes]]) -> bytes:
    """Write the ZIP byte for byte as the site's script does."""
    body, directory = b"", b""
    for name, data in files:
        sizes = struct.pack("<III", binascii.crc32(data), len(data), len(data))
        names = struct.pack("<HH", len(name.encode()), 0)
        start = len(body)
        body += b"PK\x03\x04" + struct.pack("<HHHHH", 20, 0, 0, 0, 0x21) + sizes + names
        body += name.encode() + data
        directory += b"PK\x01\x02" + struct.pack("<HHHHHH", 20, 20, 0, 0, 0, 0x21) + sizes + names
        directory += struct.pack("<HHHII", 0, 0, 0, 0, start) + name.encode()
    count = len(files)
    end = struct.pack("<HHHHIIH", 0, 0, count, count, len(directory), len(body), 0)
    return body + directory + b"PK\x05\x06" + end


def build_image(seed: bytes | None, *, manifest: bytes = bytes(range(192))) -> bytes:
    """Build an image: filler, stray magics as in real firmware, then the signed block."""
    filler = bytes(META_OFFSET // 2 - len(MAGIC)) + MAGIC
    signature = bytes(64) if seed is None else sign(seed, struct.pack("<III", 0, 0, 79) + manifest)
    block = MAGIC + struct.pack("<III", 2, 5, 264) + manifest + signature
    return filler + filler + block + struct.pack("<I", zlib.crc32(block))


@dataclass(frozen=True)
class SeedParts:
    """The files of a package, for a test to change before zipping them."""

    document: dict[str, Any]
    init: bytes
    image: bytes

    def files(self) -> list[tuple[str, bytes]]:
        return [
            ("manifest.json", json.dumps(self.document, indent=4).encode()),
            (f"{IMAGE_NAME}.dat", self.init),
            (f"{IMAGE_NAME}.bin", self.image),
        ]

    def zipped(self) -> bytes:
        return zip_stored(self.files())


def build_parts(image: bytes) -> SeedParts:
    """Describe ``image`` with a matching init packet and ``manifest.json``."""
    crc = crc16(image)
    packet = {"firmware_crc16": crc, "device_type": 0x52, "softdevice_req": [0xB6]}
    application = {
        "bin_file": f"{IMAGE_NAME}.bin",
        "dat_file": f"{IMAGE_NAME}.dat",
        "init_packet_data": packet,
    }
    return SeedParts(
        document={"manifest": {"application": application, "dfu_version": 0.5}},
        init=struct.pack("<HHIHHH", 0x52, 0xFFFF, 0xFFFFFFFF, 1, 0xB6, crc),
        image=image,
    )


def build_seed(seed: bytes | None) -> bytes:
    """Build a whole package, signed with the throwaway key ``seed``."""
    return build_parts(build_image(seed)).zipped()

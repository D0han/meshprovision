"""LoRaOTA seed packages: read one, check it, and find out who signed it.

The nightly fork's site makes a ``...-ota-seed.zip`` in the browser: a
Bluetooth DFU package (nrfutil's legacy layout) whose firmware image also
holds a copy of the signed manifest a node sends to its neighbours over
LoRa. A neighbour takes the update only when one of its own admin keys made
that signature. The layout is the one of the site's public signing script::

    ZIP    manifest.json, NAME.dat (DFU init packet), NAME.bin (image)
    image  ... magic, 12 bytes, manifest (192), signature (64), CRC32 ...

The signature covers three little-endian 32-bit numbers (0, 0 and the port
number 79) and the manifest; the CRC32 covers everything from the magic to
the signature. The manifest's fields are not documented, so they are not
interpreted here.

The file is untrusted: every size is limited before anything is unpacked,
nothing is written to disk, and a member's name is never used as a path.
Only public keys are used, and nothing here contacts a node or the site.
"""

from __future__ import annotations

import binascii
import hashlib
import io
import json
import stat
import struct
import zipfile
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from meshprovision.crypto.weakkeys import canonical_public_u
from meshprovision.crypto.xeddsa import SIGNATURE_SIZE, verify_xeddsa
from meshprovision.errors import OtaPackageError

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

__all__ = [
    "MANIFEST_SIZE",
    "PACKAGE_MAX_BYTES",
    "OtaPackage",
    "find_signer",
    "load_package",
    "parse_package",
]

_MIB: Final[int] = 1024 * 1024

PACKAGE_MAX_BYTES: Final[int] = 4 * _MIB
"""The largest file read. A real package is under 1 MiB: the chip's whole flash is."""

_IMAGE_MAX_BYTES: Final[int] = 2 * _MIB
"""The largest unpacked firmware image."""

_SMALL_MEMBER_MAX_BYTES: Final[int] = 64 * 1024
"""The largest unpacked ``manifest.json`` or init packet."""

_NAME_MAX_CHARS: Final[int] = 200
"""The longest name of a file inside the package."""

_DFU_MANIFEST: Final[str] = "manifest.json"
_MEMBER_COUNT: Final[int] = 3

_LOCAL_HEADER: Final[bytes] = b"PK\x03\x04"
_END_RECORD: Final[bytes] = b"PK\x05\x06"
_END_RECORD_SIZE: Final[int] = 22
_ZIP64_LOCATOR: Final[bytes] = b"PK\x06\x07"
_ZIP64_LOCATOR_SIZE: Final[int] = 20
_ZIP64_VERSION: Final[int] = 45
"""The "version needed to extract" from which a member uses ZIP64."""

_ENCRYPTED_FLAGS: Final[int] = 0x0041
"""General-purpose flag bits 0 (encrypted) and 6 (strong encryption)."""

_METHODS: Final[frozenset[int]] = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})

_ZIP_ERRORS: Final[tuple[type[Exception], ...]] = (
    zipfile.BadZipFile,
    zlib.error,
    struct.error,
    EOFError,
    OSError,
    RuntimeError,  # includes NotImplementedError, of an unknown feature
    ValueError,
    OverflowError,
    IndexError,
)
"""What :mod:`zipfile` raises on a file that is damaged or made to be."""

_INIT_HEAD: Final[struct.Struct] = struct.Struct("<HHIH")
"""The init packet's start: device type, revision, application version, SoftDevice count."""

_CRC16_START: Final[int] = 0xFFFF

_META_MAGIC: Final[bytes] = struct.pack("<I", 0x4D544F4C)
_META_HEADER_SIZE: Final[int] = 16
MANIFEST_SIZE: Final[int] = 192
"""Byte length of the signed manifest."""

_SIGNATURE_START: Final[int] = _META_HEADER_SIZE + MANIFEST_SIZE
_META_CHECKED_SIZE: Final[int] = _SIGNATURE_START + SIGNATURE_SIZE
"""How much of the metadata its CRC32 covers; the CRC32 itself follows."""

_META_SIZE: Final[int] = _META_CHECKED_SIZE + 4

_SIGNED_PREFIX: Final[bytes] = struct.pack("<III", 0, 0, 79)
"""What the signature covers before the manifest; 79 is LoRaOTA's port number."""


@dataclass(frozen=True, slots=True)
class OtaPackage:
    """A seed package whose structure and checksums are all right.

    Attributes:
        sha256: SHA-256 of the whole file, in hex.
        members: The names of the files inside, in the package's order.
            Untrusted text.
        image_size: Byte length of the firmware image.
        manifest: The signed manifest, not interpreted.
        signature: The signature over it.
    """

    sha256: str
    members: tuple[str, ...]
    image_size: int
    manifest: bytes
    signature: bytes

    @property
    def manifest_sha256(self) -> str:
        """SHA-256 of the manifest, in hex."""
        return hashlib.sha256(self.manifest).hexdigest()

    def is_signed_by(self, public: bytes) -> bool:
        """Check the signature against one X25519 public key."""
        return verify_xeddsa(public, _SIGNED_PREFIX + self.manifest, self.signature)


def find_signer(package: OtaPackage, keys: Iterable[bytes]) -> bytes | None:
    """Find which public key signed a package.

    Args:
        package: The package.
        keys: The X25519 public keys to try.

    Returns:
        The signer's key, with the unused top bit cleared, or ``None`` when
        none of ``keys`` signed it.
    """
    distinct = dict.fromkeys(canonical_public_u(key) for key in keys)
    return next((key for key in distinct if package.is_signed_by(key)), None)


def load_package(path: Path) -> OtaPackage:
    """Read and check a seed package.

    Args:
        path: The file; a symbolic link to one is followed.

    Returns:
        The package.

    Raises:
        OtaPackageError: If it is not a regular file (a FIFO would wait for
            a writer, a device may never end), is too large or unreadable,
            or :func:`parse_package` refuses its content.
    """
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise OtaPackageError(f"{path}: is not a regular file.")
        with path.open("rb") as handle:
            raw = handle.read(PACKAGE_MAX_BYTES + 1)
    except OSError as exc:
        raise OtaPackageError(f"{path}: could not be read: {exc}") from exc
    if len(raw) > PACKAGE_MAX_BYTES:
        raise OtaPackageError(
            f"{path}: is larger than {PACKAGE_MAX_BYTES // _MIB} MiB, far more than any seed "
            "package."
        )
    try:
        return parse_package(raw)
    except OtaPackageError as exc:
        raise OtaPackageError(f"{path}: {exc.message}", hint=exc.hint) from exc


def parse_package(raw: bytes) -> OtaPackage:
    """Check a seed package's bytes.

    Args:
        raw: The whole file.

    Returns:
        The package.

    Raises:
        OtaPackageError: If it is no seed package, or a checksum does not
            match.
    """
    members = _read_members(raw)
    image_name, init_name, stated_crc16 = _dfu_files(members)
    image = members[image_name]
    _check_crc16(image, _init_packet_crc16(members[init_name]), stated_crc16)
    meta = _signed_metadata(image)
    return OtaPackage(
        sha256=hashlib.sha256(raw).hexdigest(),
        members=tuple(members),
        image_size=len(image),
        manifest=meta[_META_HEADER_SIZE:_SIGNATURE_START],
        signature=meta[_SIGNATURE_START:_META_CHECKED_SIZE],
    )


def _not_a_package(detail: str) -> OtaPackageError:
    """Build the refusal of a file that is something else."""
    return OtaPackageError(
        f"is not a LoRaOTA seed package: {detail}.",
        hint="Give the ...-ota-seed.zip as the site's seed-ota button saved it, not unpacked "
        "or packed again.",
    )


def _damaged(detail: str) -> OtaPackageError:
    """Build the refusal of a package whose checksum is wrong."""
    return OtaPackageError(
        f"is damaged or was changed: {detail}.",
        hint="Do not flash it. Make the package again on the site.",
    )


def _read_members(raw: bytes) -> dict[str, bytes]:
    """Unpack the ZIP's files in memory, each within its size limit.

    Python's ``zipfile`` also reads a ZIP with other data before or after
    it. The site makes none, and another program could find other files in
    it, so it is refused.
    """
    end = len(raw) - _END_RECORD_SIZE
    if not raw.startswith(_LOCAL_HEADER) or end < 0 or not raw.startswith(_END_RECORD, end):
        raise _not_a_package("it is not a plain ZIP file")
    if raw.startswith(_ZIP64_LOCATOR, max(0, end - _ZIP64_LOCATOR_SIZE)):
        raise _not_a_package("it uses ZIP64")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            infos = archive.infolist()
            names = {info.filename for info in infos}
            if len(infos) != _MEMBER_COUNT or len(names) != _MEMBER_COUNT:
                raise _not_a_package(f"it holds {len(infos)} files instead of {_MEMBER_COUNT}")
            for info in infos:
                _check_member(info)
            return {info.filename: _read_member(archive, info) for info in infos}
    except _ZIP_ERRORS as exc:
        raise _not_a_package("its ZIP structure is damaged") from exc


def _size_limit(name: str) -> int:
    """Return the largest unpacked size of a member."""
    return _IMAGE_MAX_BYTES if name.endswith(".bin") else _SMALL_MEMBER_MAX_BYTES


def _check_member(info: zipfile.ZipInfo) -> None:
    """Refuse a member by its header, before anything of it is unpacked."""
    name = info.filename
    if len(name) > _NAME_MAX_CHARS or not name.isprintable() or "/" in name or "\\" in name:
        raise _not_a_package("a file in it has a name that is no plain file name")
    if info.flag_bits & _ENCRYPTED_FLAGS:
        raise _not_a_package("it is encrypted")
    if info.extract_version >= _ZIP64_VERSION:
        raise _not_a_package("it uses ZIP64 or a newer ZIP feature")
    if info.compress_type not in _METHODS:
        raise _not_a_package("it uses an unusual compression method")
    if info.file_size > _size_limit(name):
        raise _not_a_package(f"{name} in it is too large")


def _read_member(archive: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """Unpack one member, never more than its limit whatever its header says.

    ``zipfile`` already stops at the size in the header, but accepts a member
    that ends before it when the ZIP CRC32 is right.
    """
    limit = _size_limit(info.filename)
    with archive.open(info) as member:
        data = member.read(limit + 1)
    if len(data) > limit or len(data) != info.file_size:
        raise _not_a_package(f"{info.filename} in it does not have the size its header gives")
    return data


def _dfu_files(members: dict[str, bytes]) -> tuple[str, str, object]:
    """Read ``manifest.json``: the image's name, the init packet's, and the CRC16 it states."""
    if _DFU_MANIFEST not in members:
        raise _not_a_package(f"it has no {_DFU_MANIFEST}")
    try:
        document = json.loads(members[_DFU_MANIFEST].decode("utf-8"))
        parts = document["manifest"]
        application = parts["application"]
        image, init = application["bin_file"], application["dat_file"]
        crc16 = application["init_packet_data"]["firmware_crc16"]
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise _not_a_package(f"its {_DFU_MANIFEST} is not that of a firmware update") from exc
    if set(parts) - {"application", "dfu_version"}:
        raise _not_a_package("it would also update something other than the firmware")
    if not isinstance(image, str) or not isinstance(init, str):
        raise _not_a_package(f"its {_DFU_MANIFEST} is not that of a firmware update")
    if {_DFU_MANIFEST, image, init} != set(members) or not image.endswith(".bin"):
        raise _not_a_package(f"its {_DFU_MANIFEST} names other files than the ones in it")
    return image, init, crc16


def _init_packet_crc16(packet: bytes) -> int:
    """Read the image's CRC16 from the DFU init packet, which ends with it."""
    if len(packet) >= _INIT_HEAD.size:
        *_, softdevices = _INIT_HEAD.unpack_from(packet)
        if len(packet) == _INIT_HEAD.size + 2 * softdevices + 2:
            return int.from_bytes(packet[-2:], "little")
    raise _not_a_package("its init packet (.dat) has an unknown layout")


def _check_crc16(image: bytes, expected: int, stated: object) -> None:
    """Refuse an image whose CRC16 is not the one of the init packet and ``manifest.json``."""
    actual = binascii.crc_hqx(image, _CRC16_START)
    if actual != expected:
        raise _damaged("the firmware's CRC16 is not the one in the init packet (.dat)")
    if stated != expected:
        raise _damaged(f"{_DFU_MANIFEST} states another CRC16 than the init packet (.dat)")


def _signed_metadata(image: bytes) -> bytes:
    """Find the block with the signed manifest in the firmware image.

    The firmware's own code contains the magic number too, several times,
    so the CRC32 decides which place is the real one.
    """
    found = []
    is_magic_present = False
    start = image.find(_META_MAGIC)
    while start >= 0:
        is_magic_present = True
        checked = image[start : start + _META_CHECKED_SIZE]
        stored = image[start + _META_CHECKED_SIZE : start + _META_SIZE]
        if len(stored) == 4 and zlib.crc32(checked) == int.from_bytes(stored, "little"):
            found.append(checked)
        start = image.find(_META_MAGIC, start + 1)
    if len(found) == 1:
        return found[0]
    if found:
        raise _not_a_package("its firmware has more than one signed manifest")
    if is_magic_present:
        raise _damaged(
            "no signed manifest with a matching CRC32 is in its firmware (or it was never signed)"
        )
    raise _not_a_package("its firmware has no signed manifest")

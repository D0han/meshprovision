"""The device's hardware id (``MyNodeInfo.device_id``), as text.

Firmware re-reads ``device_id`` at every boot (``NodeDB.cpp``) through a
per-platform ``getDeviceId``, not from the key, so it survives the
node-number change firmware >= 2.8 makes when a node's key changes.
Stable silicon or factory ids at v2.8.3 (verified in firmware source): the
ESP32-S2/S3/C3/C6 efuse unique id, the factory MAC on a classic ESP32, the
nRF52 and nRF54 FICR device id and address, the RP2040/RP2350 unique board
id, the STM32WL 96-bit UID. Firmware 2.7 had only the ESP32-C3/S3, nRF52 and native sources
and otherwise reported whatever its state file held (2.7.9 ``NodeDB.cpp``),
so a value first seen on 2.7 may change at the upgrade: a difference is
reported, never refused on its own. Builds with PhoneAPI access control
zero it for a client that is not admin-authorized (``fillMyInfo``), and
platforms without a source leave it empty, so an empty or all-zero value
means *unknown*, never a different device.

Unreliable: a native (Linux/Portduino) node reports the id its
configuration sets, else a host network MAC (``PortduinoGlue.cpp``
``getDeviceId``), and containers can share a MAC, on one host or on
different hosts (a MAC fixed in the container or VM configuration):
:func:`trusted_device_id` treats a native node's id as unknown for every
hardware-id comparison. None: a native node with no MAC source, or an
ESP32-S/C efuse that cannot be read, leaves it empty.

It is a hardware fingerprint, not a secret, and is shown in full. A leaf
module (stdlib only).
"""

from __future__ import annotations

import re
from typing import Final

__all__ = [
    "DEVICE_ID_MAX_BYTES",
    "NATIVE_HW_MODELS",
    "device_id_hex",
    "normalize_device_id",
    "same_hardware",
    "trusted_device_id",
]

DEVICE_ID_MAX_BYTES: Final[int] = 16
"""``MyNodeInfo.device_id``'s size in the firmware (``PB_BYTES_ARRAY_T(16)``)."""

NATIVE_HW_MODELS: Final[frozenset[str]] = frozenset({"PORTDUINO"})
"""The ``hw_model`` names of native (Linux/Portduino) builds: every one that
:data:`meshprovision.chipsets.CHIPSET_BY_HW_MODEL` maps to the native chipset
(a unit test keeps the two in step)."""

_HEX: Final[re.Pattern[str]] = re.compile(r"(?:[0-9a-f]{2}){1,16}")


def device_id_hex(raw: bytes | bytearray | None) -> str:
    """Render a device-reported ``device_id`` as lowercase hex.

    Args:
        raw: The ``MyNodeInfo.device_id`` bytes, or ``None``.

    Returns:
        The hex text, or ``""`` when the value is missing, empty, all
        zero (unknown: see the module docstring) or longer than
        :data:`DEVICE_ID_MAX_BYTES` (not a value the firmware sends).
    """
    if not raw or len(raw) > DEVICE_ID_MAX_BYTES or not any(raw):
        return ""
    return bytes(raw).hex()


def normalize_device_id(text: str) -> str:
    """Normalize a stored ``device_id`` cell.

    Args:
        text: The cell text.

    Returns:
        The lowercase hex form, ``""`` for an empty or all-zero value.

    Raises:
        ValueError: If ``text`` is not 1 to 16 bytes of hex. The message
            does not repeat the value.
    """
    stripped = text.strip().lower()
    if not stripped:
        return ""
    if not _HEX.fullmatch(stripped):
        raise ValueError(
            f"device_id must be 1 to {DEVICE_ID_MAX_BYTES} bytes written as hex digits"
        )
    return stripped if stripped.strip("0") else ""


def same_hardware(recorded: str, live: str) -> bool | None:
    """Compare two device ids.

    Args:
        recorded: One normalized device id (``""`` when unknown).
        live: The other.

    Returns:
        ``None`` when either is unknown; else whether they are equal.
    """
    if not recorded or not live:
        return None
    return recorded == live


def trusted_device_id(device_id: str, hw_model: str) -> str:
    """Return ``device_id`` when it identifies the board, else ``""`` (unknown).

    Args:
        device_id: A normalized device id.
        hw_model: The node's ``hw_model`` name (``""`` when unknown).

    Returns:
        ``""`` for a native (Linux/Portduino) node, whose id is configured
        or a host MAC (see the module docstring); ``device_id`` otherwise.
    """
    if hw_model.strip().upper() in NATIVE_HW_MODELS:
        return ""
    return device_id

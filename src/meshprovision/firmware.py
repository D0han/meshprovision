"""Meshtastic firmware version and build parsing.

A leaf module (stdlib only) so that a pure module such as
:mod:`meshprovision.provisioning.plan`, which must never import
:mod:`meshprovision.crypto`, can still gate a field on the connected
device's firmware version. :mod:`meshprovision.crypto.weakkeys`
re-exports :func:`parse_firmware_version` for its CVE-2025-52464 window
checks, so existing imports from there keep working.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final

__all__ = [
    "BARE_KEY_ROTATION_MIN_FIRMWARE",
    "KEY_DERIVED_ID_MIN_FIRMWARE",
    "FirmwareOrigin",
    "bootloader_version_text",
    "build_env_text",
    "derives_node_id_from_key",
    "firmware_origin",
    "fork_build_number",
    "fork_build_time",
    "is_fork_build",
    "may_keep_rest_of_bare_key_rotation",
    "parse_firmware_version",
]

_FIRMWARE_VERSION_RE: Final[re.Pattern[str]] = re.compile(
    r"^\s*v?([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})"
)
"""``X.Y.Z``; at most six digits a part, so a hand-typed huge number is no version."""

_FORK_BUILD_RE: Final[re.Pattern[str]] = re.compile(r"\s*v?[0-9]+\.[0-9]+\.[0-9]+\.([0-9]{10})\s*")
"""``X.Y.Z.`` and the commit time as ``yyMMddHHmm``; upstream ends in a 7-digit hex hash."""

_UPSTREAM_BUILD_RE: Final[re.Pattern[str]] = re.compile(
    r"\s*v?[0-9]+\.[0-9]+\.[0-9]+\.[0-9a-f]{7}\s*"
)

_BUILD_ENV_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,63}")

_BOOTLOADER_VERSION_MAX: Final[int] = 0xFFFFFF
"""The largest ``major << 16 | minor << 8 | patch`` of one byte each."""

KEY_DERIVED_ID_MIN_FIRMWARE: Final[tuple[int, int, int]] = (2, 8, 0)
"""The first firmware that derives a node's id from its public key (``createNewIdentity``)."""

BARE_KEY_ROTATION_MIN_FIRMWARE: Final[tuple[int, int, int]] = (2, 8, 0)
"""The first firmware that keeps the rest of a bare key rotation (``isBareKeypairRotation``)."""


class FirmwareOrigin(StrEnum):
    """Whose numbering a firmware version follows."""

    FORK = "fork"
    UPSTREAM = "upstream"
    UNKNOWN = "unknown"


def parse_firmware_version(raw: str) -> tuple[int, int, int] | None:
    """Parse a Meshtastic firmware version string.

    Tolerates a leading ``v`` and a trailing build hash that Meshtastic
    appends (for example ``"2.6.12.9861e82"``).

    Args:
        raw: The raw firmware version string.

    Returns:
        A ``(major, minor, patch)`` tuple, or ``None`` if ``raw`` does not
        start with a recognizable ``[v]X.Y.Z`` prefix.
    """
    match = _FIRMWARE_VERSION_RE.match(raw)
    if match is None:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def derives_node_id_from_key(raw: str) -> bool:
    """Tell whether a firmware version derives the node id from the public key.

    Firmware >= 2.8 sets the node id to the CRC-32 of the public key at
    every boot and after every key change. An empty or unparseable version
    counts as older firmware: the callers only warn or refuse for 2.8.

    Args:
        raw: The raw firmware version string.

    Returns:
        ``True`` only for a parseable version >=
        :data:`KEY_DERIVED_ID_MIN_FIRMWARE`.
    """
    parsed = parse_firmware_version(raw)
    return parsed is not None and parsed >= KEY_DERIVED_ID_MIN_FIRMWARE


def may_keep_rest_of_bare_key_rotation(raw: str) -> bool:
    """Tell whether a firmware version may keep the rest of a bare key rotation.

    Firmware >= 2.8 applies only the keys of a security write shaped like
    a bare key rotation and keeps its other security settings. An empty
    or unparseable version counts as such firmware: a needless second
    write is harmless, a missing one drops settings.

    Args:
        raw: The raw firmware version string.

    Returns:
        ``False`` only for a parseable version below
        :data:`BARE_KEY_ROTATION_MIN_FIRMWARE`.
    """
    parsed = parse_firmware_version(raw)
    return parsed is None or parsed >= BARE_KEY_ROTATION_MIN_FIRMWARE


def is_fork_build(raw: str) -> bool:
    """Tell whether a firmware version names a build of the nightly fork.

    The fork's fourth part is ten digits (``"2.8.4.2612281054"``), and a
    greater one is a newer build; upstream's is a short commit hash
    (``"2.8.4.9634bd4"``).

    Args:
        raw: The raw firmware version string.

    Returns:
        ``True`` only for the fork's form.
    """
    return fork_build_number(raw) is not None


def fork_build_number(raw: str) -> int | None:
    """Read the fourth part of a version of the nightly fork.

    Args:
        raw: The raw firmware version string.

    Returns:
        The commit time ``yyMMddHHmm`` as a number, greater for a newer
        build, or ``None`` for a version not of the fork's form.
    """
    match = _FORK_BUILD_RE.fullmatch(raw)
    return None if match is None else int(match.group(1))


def fork_build_time(raw: str) -> datetime | None:
    """Read the commit time a version of the nightly fork ends in.

    Args:
        raw: The raw firmware version string.

    Returns:
        The time in UTC, or ``None`` for a version not of the fork's form or
        whose digits are no date and time.
    """
    number = fork_build_number(raw)
    if number is None:
        return None
    try:
        return datetime.strptime(f"20{number:010d}", "%Y%m%d%H%M").replace(tzinfo=UTC)
    except ValueError:
        return None


def firmware_origin(raw: str) -> FirmwareOrigin:
    """Tell a version of the nightly fork from an upstream one.

    Args:
        raw: The raw firmware version string.

    Returns:
        ``UNKNOWN`` for text of neither form, also for a bare ``X.Y.Z``,
        which may be either one cut short.
    """
    if is_fork_build(raw):
        return FirmwareOrigin.FORK
    if _UPSTREAM_BUILD_RE.fullmatch(raw):
        return FirmwareOrigin.UPSTREAM
    return FirmwareOrigin.UNKNOWN


def build_env_text(raw: object) -> str:
    """Normalize a device-reported build name (``MyNodeInfo.pio_env``).

    Args:
        raw: The reported value, or ``None``.

    Returns:
        The PlatformIO environment name, or ``""`` when the device
        reported none or text that cannot be one.
    """
    if not isinstance(raw, str):
        return ""
    name = raw.strip()
    return name if _BUILD_ENV_RE.fullmatch(name) else ""


def bootloader_version_text(packed: object) -> str:
    """Render ``DeviceMetadata.bootloader_version`` as ``X.Y.Z``.

    Args:
        packed: The reported ``major << 16 | minor << 8 | patch``, or
            ``None``.

    Returns:
        For example ``"2.6.3"`` for ``0x020603``, or ``""`` when the
        device reported none (0) or a number that is no such version.
    """
    if not isinstance(packed, int) or not 0 < packed <= _BOOTLOADER_VERSION_MAX:
        return ""
    return f"{packed >> 16}.{packed >> 8 & 0xFF}.{packed & 0xFF}"

"""LoRaOTA support, told from a firmware build's name.

LoRaOTA (updating a node's firmware over LoRa) exists only in some builds
of the nightly fork, and the build name says which: the ``*-tiny-router*``
builds receive and pass on an update, and the ``*-ota-hub`` build stores
packages and sends them to its neighbours but cannot update itself that
way. The build name is the PlatformIO environment, which a device reports
as ``MyNodeInfo.pio_env`` (see :func:`meshprovision.firmware.build_env_text`).

A leaf module (stdlib only).
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Final

__all__ = ["LoraOta", "build_line", "lora_ota_support"]

_NODE_BUILD: Final[re.Pattern[str]] = re.compile(r".+-tiny-router(?:-.+)?", re.IGNORECASE)
_HUB_BUILD: Final[re.Pattern[str]] = re.compile(r".+-ota-hub", re.IGNORECASE)


class LoraOta(StrEnum):
    """What a firmware build can do with LoRaOTA."""

    NODE = "node"
    HUB = "hub"
    NONE = "none"


def lora_ota_support(build_env: str) -> LoraOta | None:
    """Tell what a build can do with LoRaOTA.

    Args:
        build_env: The build name (PlatformIO environment), ``""`` when
            unknown.

    Returns:
        The support, or ``None`` when the build is unknown: that is not
        the same as :attr:`LoraOta.NONE`.
    """
    name = build_env.strip()
    if not name:
        return None
    if _HUB_BUILD.fullmatch(name):
        return LoraOta.HUB
    if _NODE_BUILD.fullmatch(name):
        return LoraOta.NODE
    return LoraOta.NONE


def build_line(build_env: str, bootloader_version: str) -> str | None:
    """Describe a device's firmware build in one line.

    Args:
        build_env: The reported build name, ``""`` when unknown.
        bootloader_version: The reported bootloader version, ``""`` when
            unknown.

    Returns:
        For example ``"firmware build: rak4631 (LoRaOTA: none), bootloader
        0.9.2"``, or ``None`` when the device reported neither.
    """
    if not build_env and not bootloader_version:
        return None
    support = lora_ota_support(build_env)
    build = "not reported" if support is None else f"{build_env} (LoRaOTA: {support.value})"
    bootloader = f", bootloader {bootloader_version}" if bootloader_version else ""
    return f"firmware build: {build}{bootloader}"

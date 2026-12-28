"""Tests for the firmware build facts: fork version, build name, bootloader, LoRaOTA."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from meshprovision.firmware import (
    FirmwareOrigin,
    bootloader_version_text,
    build_env_text,
    firmware_origin,
    fork_build_number,
    fork_build_time,
    is_fork_build,
    parse_firmware_version,
)
from meshprovision.lora_ota import LoraOta, build_line, lora_ota_support

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2.8.4.2612281054", True),
        ("v2.8.4.2612281054", True),
        (" 2.8.4.2612281054 ", True),
        ("2.8.4.9634bd4", False),
        ("2.8.4.1234567", False),  # a hash that happens to be all digits
        ("2.8.4.261228105", False),
        ("2.8.4.26122810540", False),
        ("2.8.4.2612281054-dirty", False),
        ("2.8.4", False),
        ("2612281054", False),
        ("", False),
    ],
)
def test_is_fork_build(raw: str, expected: bool) -> None:
    assert is_fork_build(raw) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2.8.4.2612262108", 2612262108),
        (" v2.8.4.2612262108 ", 2612262108),
        ("2.8.4.0912262108", 912262108),
        ("2.8.4.9634bd4", None),
        ("2.8.4.1234567", None),
        ("2.8.4.261226210", None),
        ("2.8.4.\uff12612262108", None),  # a full-width digit
        ("2.8.4", None),
        ("", None),
    ],
)
def test_fork_build_number(raw: str, expected: int | None) -> None:
    assert fork_build_number(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2.8.4.2612262108", datetime(2026, 12, 26, 21, 8, tzinfo=UTC)),
        (" v2.8.4.0901020304 ", datetime(2009, 1, 2, 3, 4, tzinfo=UTC)),
        ("2.8.4.2802290000", datetime(2028, 2, 29, tzinfo=UTC)),
        ("2.8.4.2602290000", None),
        ("2.8.4.2613012108", None),
        ("2.8.4.2612322108", None),
        ("2.8.4.2612262408", None),
        ("2.8.4.2612262160", None),
        ("2.8.4.0000000000", None),
        ("2.8.4.9634bd4", None),
        ("", None),
    ],
)
def test_fork_build_time(raw: str, expected: datetime | None) -> None:
    assert fork_build_time(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2.8.4.2612262108", FirmwareOrigin.FORK),
        ("2.8.4.9634bd4", FirmwareOrigin.UPSTREAM),
        (" v2.8.4.9634bd4 ", FirmwareOrigin.UPSTREAM),
        ("2.8.4.1234567", FirmwareOrigin.UPSTREAM),  # a hash that happens to be all digits
        ("2.8.4", FirmwareOrigin.UNKNOWN),  # cut short: it may be either
        ("2.8.4.261226210", FirmwareOrigin.UNKNOWN),  # a fork version with a digit missing
        ("2.8.4.9634bd4-dirty", FirmwareOrigin.UNKNOWN),
        ("unknown", FirmwareOrigin.UNKNOWN),
        ("", FirmwareOrigin.UNKNOWN),
    ],
)
def test_firmware_origin(raw: str, expected: FirmwareOrigin) -> None:
    assert firmware_origin(raw) is expected


def test_a_fork_version_still_parses_to_its_upstream_release() -> None:
    assert parse_firmware_version("2.8.4.2612281054") == (2, 8, 4)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("seeed_solar-tiny-router-gps", "seeed_solar-tiny-router-gps"),
        (" rak4631 ", "rak4631"),
        ("a" * 64, "a" * 64),
        ("a" * 65, ""),
        ("", ""),
        ("two words", ""),
        ("rak\x1b[31m4631", ""),
        ("-rak4631", ""),
        (None, ""),
        (b"rak4631", ""),
    ],
)
def test_build_env_text(raw: object, expected: str) -> None:
    assert build_env_text(raw) == expected


@pytest.mark.parametrize(
    ("packed", "expected"),
    [
        (0x020603, "2.6.3"),
        (0x000902, "0.9.2"),
        (0x010000, "1.0.0"),
        (0xFFFFFF, "255.255.255"),
        (0x1000000, ""),
        (0, ""),
        (-1, ""),
        (None, ""),
        ("2.6.3", ""),
    ],
)
def test_bootloader_version_text(packed: object, expected: str) -> None:
    assert bootloader_version_text(packed) == expected


@pytest.mark.parametrize(
    ("build_env", "expected"),
    [
        # Every LoRaOTA build the nightly page listed on 2026-12-28.
        ("rak4631-tiny-router", LoraOta.NODE),
        ("rak4631-tiny-router-gps", LoraOta.NODE),
        ("rak4631-tiny-router-sht", LoraOta.NODE),
        ("rak4631-tiny-router-sht-gps", LoraOta.NODE),
        ("seeed_xiao_kit-tiny-router", LoraOta.NODE),
        ("nano-g2-ultra-tiny-router", LoraOta.NODE),
        ("nano-g2-ultra-tiny-router-bme", LoraOta.NODE),
        ("seeed_solar-tiny-router", LoraOta.NODE),
        ("seeed_solar-tiny-router-gps", LoraOta.NODE),
        ("heltec-v4-ota-hub", LoraOta.HUB),
        (" Seeed_Solar-Tiny-Router ", LoraOta.NODE),
        ("seeed_solar_node", LoraOta.NONE),
        ("rak4631", LoraOta.NONE),
        ("heltec-v4", LoraOta.NONE),
        ("rak4631-tiny-routers", LoraOta.NONE),
        ("heltec-v4-ota-hub-x", LoraOta.NONE),
        ("", None),
        ("  ", None),
    ],
)
def test_lora_ota_support(build_env: str, expected: LoraOta | None) -> None:
    assert lora_ota_support(build_env) is expected


@pytest.mark.parametrize(
    ("build_env", "bootloader", "expected"),
    [
        ("rak4631", "0.9.2", "firmware build: rak4631 (LoRaOTA: none), bootloader 0.9.2"),
        ("heltec-v4-ota-hub", "", "firmware build: heltec-v4-ota-hub (LoRaOTA: hub)"),
        ("", "0.9.2", "firmware build: not reported, bootloader 0.9.2"),
        ("", "", None),
    ],
)
def test_build_line(build_env: str, bootloader: str, expected: str | None) -> None:
    assert build_line(build_env, bootloader) == expected

"""Protobuf-first enum tables for Role, HardwareModel, and LoRa RegionCode.

loranet.pl reports ``role`` and ``hw_model`` as human-ish strings (for
example ``"Client"``, ``"T-Beam"``) while lorastats.pl reports the same
fields as protobuf integers. This module is what reconciles the two: it
loads the canonical name/number tables from the installed ``meshtastic``
protobufs when available, and normalizes any input -- name, alias, or
number -- against them.

**No meshtastic import happens at module import time.** ``meshtastic`` is
an optional runtime dependency; this module must import cleanly even when
it is absent. All protobuf access happens lazily, inside the
:func:`functools.cache`-decorated table builders, guarded by
``try/except (ImportError, AttributeError, TypeError)``. When the
protobufs are unavailable (or the expected attribute path has moved), a
curated fallback table is used instead and a warning is logged via the
stdlib ``logging`` module (this module stays dependency-free; the
application's structlog configuration routes stdlib log records
alongside its own).

The fallback tables (``_FALLBACK_ROLE``, ``_FALLBACK_HW_MODEL``,
``_FALLBACK_REGION``) are module-level, ``Final`` dicts kept importable
under those private-but-stable names specifically so a later test layer
can assert they agree with the real protobufs whenever those are
installed.

:data:`MODULE_SECTIONS` (the module-config section names) and
:data:`MODULES_WITHOUT_ENABLED` live here as the one leaf both the planner and
the template validator read; so does :func:`section_field_bounds`, the
protobuf-derived range of every numeric template field, read lazily like the
enum tables.
"""

from __future__ import annotations

import importlib
import logging
import re
import sys
import types
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from typing import Final

from meshprovision.errors import EnumMappingError

__all__ = [
    "MODULES_WITHOUT_ENABLED",
    "MODULE_SECTIONS",
    "EnumSource",
    "EnumTable",
    "enum_tables",
    "gps_mode_table",
    "hw_model_table",
    "modem_preset_table",
    "normalize_enum_name",
    "packet_signature_policy_table",
    "rebroadcast_mode_table",
    "region_table",
    "role_table",
    "section_field_bounds",
]

_logger = logging.getLogger(__name__)

MODULE_SECTIONS: Final[tuple[str, ...]] = (
    "mqtt",
    "serial",
    "external_notification",
    "store_forward",
    "range_test",
    "telemetry",
    "canned_message",
    "audio",
    "remote_hardware",
    "neighbor_info",
    "ambient_lighting",
    "detection_sensor",
    "paxcounter",
    "traffic_management",
)
"""Exactly the ``LocalModuleConfig`` field names ``Node.writeConfig`` accepts."""

MODULES_WITHOUT_ENABLED: Final[frozenset[str]] = frozenset(
    {"ambient_lighting", "audio", "telemetry", "traffic_management"}
)
"""The :data:`MODULE_SECTIONS` whose config message has no ``enabled`` field, so
``enabled_options``/``disabled_options`` cannot switch them. Spelled out rather
than read off the protobufs, which this module never imports at import time;
``test_writable_sections_contract.py`` checks it against them."""

# ---------------------------------------------------------------------------
# Candidate protobuf module/attribute paths, newest layout first.
# ---------------------------------------------------------------------------

_ROLE_PATHS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("meshtastic.protobuf.config_pb2", ("Config", "DeviceConfig", "Role")),
    ("meshtastic.config_pb2", ("Config", "DeviceConfig", "Role")),
)
_HW_MODEL_PATHS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("meshtastic.protobuf.mesh_pb2", ("HardwareModel",)),
    ("meshtastic.mesh_pb2", ("HardwareModel",)),
)
_REGION_PATHS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("meshtastic.protobuf.config_pb2", ("Config", "LoRaConfig", "RegionCode")),
    ("meshtastic.config_pb2", ("Config", "LoRaConfig", "RegionCode")),
)
_REBROADCAST_MODE_PATHS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("meshtastic.protobuf.config_pb2", ("Config", "DeviceConfig", "RebroadcastMode")),
    ("meshtastic.config_pb2", ("Config", "DeviceConfig", "RebroadcastMode")),
)
_MODEM_PRESET_PATHS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("meshtastic.protobuf.config_pb2", ("Config", "LoRaConfig", "ModemPreset")),
    ("meshtastic.config_pb2", ("Config", "LoRaConfig", "ModemPreset")),
)
_GPS_MODE_PATHS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("meshtastic.protobuf.config_pb2", ("Config", "PositionConfig", "GpsMode")),
    ("meshtastic.config_pb2", ("Config", "PositionConfig", "GpsMode")),
)
_PACKET_SIGNATURE_POLICY_PATHS: Final[tuple[tuple[str, tuple[str, ...]], ...]] = (
    ("meshtastic.protobuf.config_pb2", ("Config", "SecurityConfig", "PacketSignaturePolicy")),
    ("meshtastic.config_pb2", ("Config", "SecurityConfig", "PacketSignaturePolicy")),
)

_SECTION_MESSAGE_PATHS: Final[Mapping[str, tuple[tuple[str, tuple[str, ...]], ...]]] = (
    types.MappingProxyType(
        {
            "device": (
                ("meshtastic.protobuf.config_pb2", ("Config", "DeviceConfig")),
                ("meshtastic.config_pb2", ("Config", "DeviceConfig")),
            ),
            "lora": (
                ("meshtastic.protobuf.config_pb2", ("Config", "LoRaConfig")),
                ("meshtastic.config_pb2", ("Config", "LoRaConfig")),
            ),
            "position": (
                ("meshtastic.protobuf.config_pb2", ("Config", "PositionConfig")),
                ("meshtastic.config_pb2", ("Config", "PositionConfig")),
            ),
            "power": (
                ("meshtastic.protobuf.config_pb2", ("Config", "PowerConfig")),
                ("meshtastic.config_pb2", ("Config", "PowerConfig")),
            ),
            "security": (
                ("meshtastic.protobuf.config_pb2", ("Config", "SecurityConfig")),
                ("meshtastic.config_pb2", ("Config", "SecurityConfig")),
            ),
            "telemetry": (
                ("meshtastic.protobuf.module_config_pb2", ("ModuleConfig", "TelemetryConfig")),
                ("meshtastic.module_config_pb2", ("ModuleConfig", "TelemetryConfig")),
            ),
            "neighbor_info": (
                ("meshtastic.protobuf.module_config_pb2", ("ModuleConfig", "NeighborInfoConfig")),
                ("meshtastic.module_config_pb2", ("ModuleConfig", "NeighborInfoConfig")),
            ),
            "default_channel": (
                ("meshtastic.protobuf.channel_pb2", ("ModuleSettings",)),
                ("meshtastic.channel_pb2", ("ModuleSettings",)),
            ),
        }
    )
)
"""Candidate paths of the protobuf message each template section's fields are
written into (see ``provisioning/device_write.py``), newest layout first; the
field names match one-to-one."""

_FLOAT32_MAX: Final[float] = 3.4028234663852886e38
"""The largest finite float32: a protobuf ``float`` field silently stores inf above it."""

# ---------------------------------------------------------------------------
# Curated fallback tables, used only when the protobufs cannot be loaded.
# Verified 2026-08-24 against installed meshtastic==2.7.11 protobufs
# (meshtastic.protobuf.config_pb2 / mesh_pb2). Members that could not be
# confirmed against a real protobuf enum were omitted rather than guessed.
# ---------------------------------------------------------------------------

_FALLBACK_ROLE: Final[dict[str, int]] = {
    "CLIENT": 0,
    "CLIENT_MUTE": 1,
    "ROUTER": 2,
    "ROUTER_CLIENT": 3,
    "REPEATER": 4,
    "TRACKER": 5,
    "SENSOR": 6,
    "TAK": 7,
    "CLIENT_HIDDEN": 8,
    "LOST_AND_FOUND": 9,
    "TAK_TRACKER": 10,
    "ROUTER_LATE": 11,
    "CLIENT_BASE": 12,
}

# ITU1_70CM through ITU2_125CM (34-37) verified 2026-11-07 against meshtastic
# commit 0a1835760c2437314a2d3544bbdd8b6fead559bc and unchanged at
# c02cc5523925a348e50e46151fb67511bd9be2a4 (2026-12-10), the pinned dependency.
_FALLBACK_REGION: Final[dict[str, int]] = {
    "UNSET": 0,
    "US": 1,
    "EU_433": 2,
    "EU_868": 3,
    "CN": 4,
    "JP": 5,
    "ANZ": 6,
    "KR": 7,
    "TW": 8,
    "RU": 9,
    "IN": 10,
    "NZ_865": 11,
    "TH": 12,
    "LORA_24": 13,
    "UA_433": 14,
    "UA_868": 15,
    "MY_433": 16,
    "MY_919": 17,
    "SG_923": 18,
    "PH_433": 19,
    "PH_868": 20,
    "PH_915": 21,
    "ANZ_433": 22,
    "KZ_433": 23,
    "KZ_863": 24,
    "NP_865": 25,
    "BR_902": 26,
    "ITU1_2M": 27,
    "ITU2_2M": 28,
    "EU_866": 29,
    "EU_874": 30,
    "EU_917": 31,
    "EU_N_868": 32,
    "ITU3_2M": 33,
    "ITU1_70CM": 34,
    "ITU2_70CM": 35,
    "ITU3_70CM": 36,
    "ITU2_125CM": 37,
}

# Every key of chipsets.CHIPSET_BY_HW_MODEL that could be confirmed against
# a real HardwareModel protobuf enum is present here. "RAK4630" and
# "NRF52840DK" appear in CHIPSET_BY_HW_MODEL (their MCU is well known) but
# have no corresponding entry in the installed protobuf's HardwareModel
# enum, so -- per the "drop rather than guess" rule -- they are omitted
# from this fallback table; they degrade gracefully to Chipset.UNKNOWN
# whenever the real protobuf table (which also lacks them) is in effect.
_FALLBACK_HW_MODEL: Final[dict[str, int]] = {
    "UNSET": 0,
    "TLORA_V2": 1,
    "TLORA_V1": 2,
    "TLORA_V2_1_1P6": 3,
    "TBEAM": 4,
    "HELTEC_V2_0": 5,
    "TBEAM_V0P7": 6,
    "T_ECHO": 7,
    "TLORA_V1_1P3": 8,
    "RAK4631": 9,
    "HELTEC_V2_1": 10,
    "HELTEC_V1": 11,
    "LILYGO_TBEAM_S3_CORE": 12,
    "RAK11200": 13,
    "NANO_G1": 14,
    "TLORA_V2_1_1P8": 15,
    "TLORA_T3_S3": 16,
    "NANO_G1_EXPLORER": 17,
    "NANO_G2_ULTRA": 18,
    "WIO_WM1110": 21,
    "STATION_G1": 25,
    "RAK11310": 26,
    "MAKERFABS_TRACKER": 27,
    "MAKERFABS_RESERVED": 28,
    "CANARYONE": 29,
    "RP2040_LORA": 30,
    "STATION_G2": 31,
    "LORA_RELAY_V1": 32,
    "PORTDUINO": 37,
    "DIY_V1": 39,
    "NRF52840_PCA10059": 40,
    "M5STACK": 42,
    "HELTEC_V3": 43,
    "HELTEC_WSL_V3": 44,
    "RPI_PICO": 47,
    "HELTEC_WIRELESS_TRACKER": 48,
    "HELTEC_WIRELESS_PAPER": 49,
    "T_DECK": 50,
    "T_WATCH_S3": 51,
    "PICOMPUTER_S3": 52,
    "HELTEC_HT62": 53,
    "EBYTE_ESP32_S3": 54,
    "ESP32_S3_PICO": 55,
    "UNPHONE": 59,
    "CDEBYTE_EORA_S3": 61,
    "NRF52_PROMICRO_DIY": 63,
    "HELTEC_VISION_MASTER_T190": 66,
    "HELTEC_VISION_MASTER_E213": 67,
    "HELTEC_VISION_MASTER_E290": 68,
    "HELTEC_MESH_NODE_T114": 69,
    "SENSECAP_INDICATOR": 70,
    "TRACKER_T1000_E": 71,
    "RAK3172": 72,
    "WIO_E5": 73,
    "RP2040_FEATHER_RFM95": 76,
    "RPI_PICO2": 79,
    "M5STACK_CORES3": 80,
    "SEEED_XIAO_S3": 81,
    "TLORA_C6": 83,
    "XIAO_NRF52_KIT": 88,
    "PRIVATE_HW": 255,
}

_FALLBACK_REBROADCAST_MODE: Final[dict[str, int]] = {
    "ALL": 0,
    "ALL_SKIP_DECODING": 1,
    "LOCAL_ONLY": 2,
    "KNOWN_ONLY": 3,
    "NONE": 4,
    "CORE_PORTNUMS_ONLY": 5,
}

# TINY_FAST through MEDIUM_TURBO (14-16) verified 2026-11-07 against meshtastic
# commit 0a1835760c2437314a2d3544bbdd8b6fead559bc and unchanged at
# c02cc5523925a348e50e46151fb67511bd9be2a4 (2026-12-10), the pinned dependency.
_FALLBACK_MODEM_PRESET: Final[dict[str, int]] = {
    "LONG_FAST": 0,
    "LONG_SLOW": 1,
    "VERY_LONG_SLOW": 2,
    "MEDIUM_SLOW": 3,
    "MEDIUM_FAST": 4,
    "SHORT_SLOW": 5,
    "SHORT_FAST": 6,
    "LONG_MODERATE": 7,
    "SHORT_TURBO": 8,
    "LONG_TURBO": 9,
    "LITE_FAST": 10,
    "LITE_SLOW": 11,
    "NARROW_FAST": 12,
    "NARROW_SLOW": 13,
    "TINY_FAST": 14,
    "TINY_SLOW": 15,
    "MEDIUM_TURBO": 16,
}

_FALLBACK_GPS_MODE: Final[dict[str, int]] = {
    "DISABLED": 0,
    "ENABLED": 1,
    "NOT_PRESENT": 2,
}

# Verified 2026-10-02 against meshtastic commit be366660 and unchanged at
# c02cc5523925a348e50e46151fb67511bd9be2a4 (2026-12-10), meshtastic/python's
# unreleased master branch -- see pyproject.toml. Not yet in any tagged PyPI release.
_FALLBACK_PACKET_SIGNATURE_POLICY: Final[dict[str, int]] = {
    "PACKET_SIGNATURE_POLICY_COMPATIBLE": 0,
    "PACKET_SIGNATURE_POLICY_BALANCED": 1,
    "PACKET_SIGNATURE_POLICY_STRICT": 2,
}


class EnumSource(StrEnum):
    """Where an :class:`EnumTable`'s contents came from."""

    PROTOBUF = "protobuf"
    FALLBACK = "fallback"


@dataclass(frozen=True, slots=True)
class EnumTable:
    """A bidirectional, alias-tolerant name/number table for one protobuf enum.

    Attributes:
        name: Short identifier for this table (``"role"``, ``"hw_model"``,
            or ``"region"``).
        source: Whether this table's data came from the installed
            protobufs or the bundled fallback.
        name_to_value: Read-only mapping from canonical ``UPPER_SNAKE``
            name to numeric value.
        value_to_name: Read-only mapping from numeric value to its
            canonical name (the first name encountered, when the
            protobuf enum has aliases sharing one number).
    """

    name: str
    source: EnumSource
    name_to_value: Mapping[str, int]
    value_to_name: Mapping[int, str]

    def names(self) -> tuple[str, ...]:
        """Return every canonical name, ordered by ascending numeric value.

        Returns:
            A tuple of canonical names.
        """
        return tuple(name for _, name in sorted(self.value_to_name.items()))

    def normalize(self, name: str) -> str:
        """Canonicalize a name string. Pure string operation; never raises.

        Args:
            name: A candidate name, in any case/spacing convention.

        Returns:
            The canonicalized form, via :func:`normalize_enum_name`.
        """
        return normalize_enum_name(name)

    def to_name(self, value: int | str) -> str:
        """Resolve ``value`` to its canonical name.

        An ``int`` is looked up directly. A ``str`` of all ASCII digits is
        reinterpreted as an ``int`` and looked up the same way (loranet
        and lorastats sometimes stringify numeric enum values). Any other
        ``str`` is normalized and confirmed present, returning the
        normalized name itself.

        Args:
            value: A numeric value, a digit string, or a name string.

        Returns:
            The canonical name.

        Raises:
            EnumMappingError: If ``value`` cannot be resolved to a known
                name.
        """
        if isinstance(value, int) and not isinstance(value, bool):
            name = self.value_to_name.get(value)
            if name is not None:
                return name
            raise EnumMappingError(
                f"Unknown {self.name} value: {value!r}",
                enum_name=self.name,
                value=value,
                known=self.names(),
            )
        if isinstance(value, str):
            token = value.strip()
            if token.isascii() and token.isdigit():
                return self.to_name(int(token))
            normalized = self.normalize(value)
            if normalized in self.name_to_value:
                return normalized
            raise EnumMappingError(
                f"Unknown {self.name} value: {value!r}",
                enum_name=self.name,
                value=value,
                known=self.names(),
            )
        raise EnumMappingError(
            f"Unknown {self.name} value: {value!r}",
            enum_name=self.name,
            value=str(value),
            known=self.names(),
        )

    def to_value(self, name: str | int) -> int:
        """Resolve ``name`` to its numeric value. The mirror of :meth:`to_name`.

        A ``str`` is normalized and looked up directly. An ``int`` is
        confirmed to already be a known value and returned unchanged.

        Args:
            name: A name string, or a numeric value already.

        Returns:
            The numeric value.

        Raises:
            EnumMappingError: If ``name`` cannot be resolved to a known
                value.
        """
        if isinstance(name, str):
            token = name.strip()
            if token.isascii() and token.isdigit():
                return self.to_value(int(token))
            normalized = self.normalize(name)
            value = self.name_to_value.get(normalized)
            if value is not None:
                return value
            raise EnumMappingError(
                f"Unknown {self.name} name: {name!r}",
                enum_name=self.name,
                value=name,
                known=self.names(),
            )
        if isinstance(name, int) and not isinstance(name, bool):
            if name in self.value_to_name:
                return name
            raise EnumMappingError(
                f"Unknown {self.name} name: {name!r}",
                enum_name=self.name,
                value=name,
                known=self.names(),
            )
        raise EnumMappingError(
            f"Unknown {self.name} name: {name!r}",
            enum_name=self.name,
            value=str(name),
            known=self.names(),
        )

    def try_name(self, value: int | str) -> str | None:
        """Like :meth:`to_name`, returning ``None`` instead of raising.

        Args:
            value: A numeric value, a digit string, or a name string.

        Returns:
            The canonical name, or ``None`` if unresolved.
        """
        try:
            return self.to_name(value)
        except EnumMappingError:
            return None

    def try_value(self, name: str | int) -> int | None:
        """Like :meth:`to_value`, returning ``None`` instead of raising.

        Args:
            name: A name string, or a numeric value already.

        Returns:
            The numeric value, or ``None`` if unresolved.
        """
        try:
            return self.to_value(name)
        except EnumMappingError:
            return None


def normalize_enum_name(name: str) -> str:
    """Canonicalize an enum name string for lookup purposes.

    Strips surrounding whitespace, upper-cases, replaces ``-`` and spaces
    with ``_``, collapses runs of ``_`` to one, and strips leading/
    trailing ``_``. This is what reconciles loranet's human-ish strings
    (``"Client"``, ``"Router Client"``, ``"T-Beam"``) against protobuf
    names (``"CLIENT"``, ``"ROUTER_CLIENT"``, ``"TBEAM"`` would still
    differ, but ``"T_BEAM"``-style variants converge).

    This function does no table lookup and never raises.

    Args:
        name: A candidate name, in any case/spacing convention.

    Returns:
        The canonicalized ``UPPER_SNAKE`` form.
    """
    token = name.strip().upper()
    token = token.replace("-", "_").replace(" ", "_")
    token = re.sub(r"_+", "_", token)
    return token.strip("_")


def _load_protobuf_items(
    paths: tuple[tuple[str, tuple[str, ...]], ...],
) -> list[tuple[str, int]] | None:
    """Try each candidate protobuf module/attribute path in order.

    Args:
        paths: Candidate ``(module_path, attribute_chain)`` pairs, newest
            layout first.

    Returns:
        The first non-empty list of ``(name, number)`` pairs found, or
        ``None`` if every candidate failed.
    """
    for module_path, attr_chain in paths:
        try:
            obj: object = importlib.import_module(module_path)
            for attr in attr_chain:
                obj = getattr(obj, attr)
            descriptor = getattr(obj, "DESCRIPTOR", None)
            if descriptor is not None:
                items = [(v.name, v.number) for v in descriptor.values]
            else:
                items = list(obj.items())  # type: ignore[attr-defined]
            if items:
                return items
        except (ImportError, AttributeError, TypeError):
            continue
    return None


def _build_table(
    name: str, paths: tuple[tuple[str, tuple[str, ...]], ...], fallback: Mapping[str, int]
) -> EnumTable:
    """Build an :class:`EnumTable`, preferring the installed protobufs.

    Args:
        name: Short identifier for the resulting table.
        paths: Candidate protobuf module/attribute paths to try.
        fallback: The curated fallback name-to-value mapping to use if
            every protobuf path fails.

    Returns:
        The constructed, immutable :class:`EnumTable`.
    """
    items = _load_protobuf_items(paths)
    if items is None:
        _logger.warning(
            "meshtastic protobufs unavailable; using the bundled fallback table for %s", name
        )
        items = list(fallback.items())
        source = EnumSource.FALLBACK
    else:
        source = EnumSource.PROTOBUF

    name_to_value: dict[str, int] = {}
    value_to_name: dict[int, str] = {}
    for raw_name, value in items:
        canonical = normalize_enum_name(raw_name)
        name_to_value[canonical] = value
        if value not in value_to_name:
            value_to_name[value] = canonical

    return EnumTable(
        name=name,
        source=source,
        name_to_value=types.MappingProxyType(name_to_value),
        value_to_name=types.MappingProxyType(value_to_name),
    )


@cache
def role_table() -> EnumTable:
    """Return the Role enum table, cached after first build.

    Returns:
        The :class:`EnumTable` for ``config.device.role``.
    """
    return _build_table("role", _ROLE_PATHS, _FALLBACK_ROLE)


@cache
def hw_model_table() -> EnumTable:
    """Return the HardwareModel enum table, cached after first build.

    Returns:
        The :class:`EnumTable` for the device's ``hw_model``.
    """
    return _build_table("hw_model", _HW_MODEL_PATHS, _FALLBACK_HW_MODEL)


@cache
def region_table() -> EnumTable:
    """Return the LoRa RegionCode enum table, cached after first build.

    Returns:
        The :class:`EnumTable` for ``config.lora.region``.
    """
    return _build_table("region", _REGION_PATHS, _FALLBACK_REGION)


@cache
def rebroadcast_mode_table() -> EnumTable:
    """Return the RebroadcastMode enum table, cached after first build.

    Used only for template-load-time validation of
    ``device.rebroadcast_mode`` -- deliberately not part of
    :func:`enum_tables`, which drives the ODS dropdown lists.

    Returns:
        The :class:`EnumTable` for ``config.device.rebroadcast_mode``.
    """
    return _build_table("rebroadcast_mode", _REBROADCAST_MODE_PATHS, _FALLBACK_REBROADCAST_MODE)


@cache
def modem_preset_table() -> EnumTable:
    """Return the ModemPreset enum table, cached after first build.

    Used only for template-load-time validation of
    ``lora.modem_preset`` -- deliberately not part of :func:`enum_tables`,
    which drives the ODS dropdown lists.

    Returns:
        The :class:`EnumTable` for ``config.lora.modem_preset``.
    """
    return _build_table("modem_preset", _MODEM_PRESET_PATHS, _FALLBACK_MODEM_PRESET)


@cache
def gps_mode_table() -> EnumTable:
    """Return the GpsMode enum table, cached after first build.

    Used only for template-load-time validation of ``position.gps_mode``
    -- deliberately not part of :func:`enum_tables`, which drives the ODS
    dropdown lists.

    Returns:
        The :class:`EnumTable` for ``config.position.gps_mode``.
    """
    return _build_table("gps_mode", _GPS_MODE_PATHS, _FALLBACK_GPS_MODE)


@cache
def packet_signature_policy_table() -> EnumTable:
    """Return the PacketSignaturePolicy enum table, cached after first build.

    Used only for template-load-time validation of
    ``security.packet_signature_policy`` -- deliberately not part of
    :func:`enum_tables`, which drives the ODS dropdown lists.

    Returns:
        The :class:`EnumTable` for ``config.security.packet_signature_policy``.
    """
    return _build_table(
        "packet_signature_policy",
        _PACKET_SIGNATURE_POLICY_PATHS,
        _FALLBACK_PACKET_SIGNATURE_POLICY,
    )


@cache
def section_field_bounds(section: str) -> Mapping[str, tuple[int | float, int | float]]:
    """Return the inclusive range of every numeric field of a template section's message.

    Read off the installed protobufs' field types, lazily and cached like
    the enum tables. Integer bounds stay ``int`` so a huge value compares
    exactly; ``float`` fields are bounded by the largest finite float32.

    Args:
        section: A template section name (``"device"``, ``"telemetry"``,
            ``"default_channel"``, ...).

    Returns:
        ``{field_name: (minimum, maximum)}``; empty, with a warning logged,
        when the protobufs are unavailable -- the firmware then remains
        the only range check, as it was before this one existed.

    Raises:
        KeyError: If ``section`` is not a template section name.
    """
    fields = _load_protobuf_fields(_SECTION_MESSAGE_PATHS[section])
    if fields is None:
        _logger.warning(
            "meshtastic protobufs unavailable; %s field ranges are not checked", section
        )
        return types.MappingProxyType({})

    # Importable whenever the meshtastic protobufs just were.
    from google.protobuf.descriptor import FieldDescriptor

    int32 = (-(2**31), 2**31 - 1)
    uint32 = (0, 2**32 - 1)
    int64 = (-(2**63), 2**63 - 1)
    uint64 = (0, 2**64 - 1)
    by_type: dict[int, tuple[int | float, int | float]] = {
        FieldDescriptor.TYPE_INT32: int32,
        FieldDescriptor.TYPE_SINT32: int32,
        FieldDescriptor.TYPE_SFIXED32: int32,
        FieldDescriptor.TYPE_UINT32: uint32,
        FieldDescriptor.TYPE_FIXED32: uint32,
        FieldDescriptor.TYPE_INT64: int64,
        FieldDescriptor.TYPE_SINT64: int64,
        FieldDescriptor.TYPE_SFIXED64: int64,
        FieldDescriptor.TYPE_UINT64: uint64,
        FieldDescriptor.TYPE_FIXED64: uint64,
        FieldDescriptor.TYPE_FLOAT: (-_FLOAT32_MAX, _FLOAT32_MAX),
        FieldDescriptor.TYPE_DOUBLE: (-sys.float_info.max, sys.float_info.max),
    }
    return types.MappingProxyType(
        {name: by_type[field_type] for name, field_type in fields if field_type in by_type}
    )


def _load_protobuf_fields(
    paths: tuple[tuple[str, tuple[str, ...]], ...],
) -> list[tuple[str, int]] | None:
    """Try each candidate protobuf message path in order.

    Args:
        paths: Candidate ``(module_path, attribute_chain)`` pairs, newest
            layout first.

    Returns:
        The first resolvable message's ``(field name, field type)`` pairs,
        or ``None`` if every candidate failed.
    """
    for module_path, attr_chain in paths:
        try:
            obj: object = importlib.import_module(module_path)
            for attr in attr_chain:
                obj = getattr(obj, attr)
            return [(field.name, field.type) for field in obj.DESCRIPTOR.fields]  # type: ignore[attr-defined]
        except (ImportError, AttributeError, TypeError):
            continue
    return None


def enum_tables() -> Mapping[str, EnumTable]:
    """Return all three enum tables, keyed by short name.

    This is what ``db/schema.py`` iterates to build the ODS
    ``table:content-validation`` dropdown lists for the ``role``,
    ``hw_model`` and ``region`` columns.

    Returns:
        A read-only mapping ``{"role": ..., "hw_model": ..., "region": ...}``.
    """
    return types.MappingProxyType(
        {
            "role": role_table(),
            "hw_model": hw_model_table(),
            "region": region_table(),
        }
    )

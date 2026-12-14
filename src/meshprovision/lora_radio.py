"""Which LoRa band a board's radio can tune, for the boards where that is certain.

Firmware 2.8 refuses a region its radio cannot use (``checkConfigRegion``,
``RadioInterface.cpp`` 2.8.0 to 2.8.3): a 2.4 GHz region needs a radio
whose ``wideLora()`` is true (SX128x, LR1120, LR1121, LR2021), a sub-GHz
region one whose ``supportsSubGhz()`` is (every radio but the SX128x);
firmware 2.7 reverts ``LORA_24`` to ``UNSET`` at boot on a radio that is
not wide (``main.cpp``, 2.7.9). The device reports no radio chip, only its
``hw_model``, and one ``hw_model`` can cover boards with different radios
(``TLORA_T3_S3`` ships with an SX1262, SX1276 or SX1280), so only the
boards below are listed: every firmware v2.8.3.65961e2 variant that builds
that ``hw_model`` (``architecture.h`` ``HW_VENDOR``) defines radios of one
kind only. Every other board is unknown and never refused. A leaf module
(stdlib only).
"""

from __future__ import annotations

from typing import Final

__all__ = ["SUB_GHZ_ONLY_HW_MODELS", "WIDE_ONLY_HW_MODELS", "radio_band_problem"]

SUB_GHZ_ONLY_HW_MODELS: Final[frozenset[str]] = frozenset(
    {
        # RAK4630 module (SX1262), every RAK4630-based variant included
        "RAK4631",
        "HELTEC_V3",  # SX1262
        "HELTEC_WSL_V3",  # SX1262
        "HELTEC_MESH_NODE_T114",  # SX1262
        "T_ECHO",  # SX1262 or SX1268
        "TBEAM",  # SX1276, SX1262 or SX1268
        "TRACKER_T1000_E",  # LR1110, which has no 2.4 GHz LoRa
    }
)
"""Boards whose radio cannot tune 2.4 GHz."""

WIDE_ONLY_HW_MODELS: Final[frozenset[str]] = frozenset({"BETAFPV_2400_TX"})
"""Boards whose only radio is an SX128x, which cannot tune below 2.4 GHz."""


def radio_band_problem(hw_model: str, *, wide_region: bool) -> str | None:
    """Tell why a board's radio cannot use a region, when that is certain.

    Args:
        hw_model: The device's canonical ``hw_model`` name (``""`` when
            unknown).
        wide_region: Whether the region is a 2.4 GHz one
            (:attr:`~meshprovision.lora_regions.RegionBand.wide`).

    Returns:
        The reason, or ``None`` when the radio can, or may, use it.
    """
    if wide_region and hw_model in SUB_GHZ_ONLY_HW_MODELS:
        return f"a {hw_model} has a sub-GHz radio only, which cannot tune 2.4 GHz"
    if not wide_region and hw_model in WIDE_ONLY_HW_MODELS:
        return f"a {hw_model} has a 2.4 GHz (SX128x) radio only, which cannot tune below 2.4 GHz"
    return None

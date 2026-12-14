"""Plan checks against what the device says about itself.

Three device facts the template cannot know: the hardware id
(``MyNodeInfo.device_id``, :func:`device_id_warning`), the firmware's own
region -> preset map (``FromRadio.region_presets``, firmware 2.8 and
later: :func:`region_table_differences` cross-checks this build's
:data:`~meshprovision.lora_regions.REGION_BANDS` against it), and the
board, which for some boards fixes the radio
(:mod:`meshprovision.lora_radio`). :func:`device_lora_refusal` refuses a
``lora`` write the device says it cannot run.

Pure, like :mod:`~meshprovision.provisioning.plan`: no I/O, nothing from
``meshtastic``. Nothing here was tried on a device.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from meshprovision.device_id import same_hardware, trusted_device_id
from meshprovision.errors import PlanConflictError
from meshprovision.lora_radio import radio_band_problem
from meshprovision.lora_regions import REGION_BANDS
from meshprovision.provisioning.plan_warnings import PlanWarning, PlanWarningCode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from meshprovision.provisioning.detect_types import RegionPresetGroup
    from meshprovision.provisioning.plan_types import PlanInputs

__all__ = [
    "device_id_warning",
    "device_lora_refusal",
    "region_table_differences",
    "region_table_warning",
]

_EU_SIBLINGS: Final[tuple[str, ...]] = ("EU_868", "EU_866", "EU_N_868")
"""The regions firmware 2.8 advertises with their joint preset list (``PRESETS_EU_SUPERSET``)."""

_NO_REGION: Final[str] = "UNSET"
"""A build pinning a preset advertises it under ``UNSET`` (``USERPREFS``): not a region."""


def device_id_warning(inputs: PlanInputs) -> PlanWarning | None:
    """Warn when the device's hardware id differs from the one its row recorded.

    A difference is reported, not refused: the hardware id of a board
    first recorded on firmware 2.7 can change at the 2.8 upgrade (see
    :mod:`meshprovision.device_id`).

    Args:
        inputs: The plan inputs.

    Returns:
        The warning, or ``None`` when there is no row, or either id is
        unknown, or they agree.
    """
    record = inputs.db_entry
    live_id = trusted_device_id(inputs.live.device_id, inputs.live.hw_model)
    if record is None or same_hardware(record.device_id, live_id) is not False:
        return None
    return PlanWarning(
        PlanWarningCode.DEVICE_ID_CHANGED,
        f"{inputs.live.node_id.display} reports device_id {inputs.live.device_id}, but the "
        f"database recorded {record.device_id}: this node id is on other hardware (a swapped "
        "board, or a clone of the node's key), or the firmware upgrade from 2.7 changed how "
        "it derives the id. Applying the plan records the new id.",
    )


def _our_presets(region: str) -> frozenset[str]:
    """The presets this build expects the firmware to advertise for ``region``."""
    if region in _EU_SIBLINGS:
        return frozenset().union(*(REGION_BANDS[name].presets for name in _EU_SIBLINGS))
    return REGION_BANDS[region].presets


def _region_difference(region: str, group: RegionPresetGroup) -> str | None:
    """Describe how one advertised region differs from this build's row, or ``None``."""
    band = REGION_BANDS[region]
    theirs = frozenset(group.presets)
    ours = _our_presets(region)
    parts = []
    if theirs - ours:
        parts.append(f"the firmware also runs {', '.join(sorted(theirs - ours))}")
    if ours - theirs:
        parts.append(f"the firmware does not run {', '.join(sorted(ours - theirs))}")
    if group.default_preset != band.default_preset:
        parts.append(f"its default preset is {group.default_preset}, not {band.default_preset}")
    if group.licensed_only != band.licensed_only:
        parts.append(
            "the firmware lets only a licensed owner set it"
            if group.licensed_only
            else "the firmware does not require a licensed owner"
        )
    return f"{region}: {'; '.join(parts)}" if parts else None


def region_table_differences(
    region_presets: Mapping[str, RegionPresetGroup] | None,
) -> tuple[str, ...]:
    """Cross-check this build's region table against the firmware's own map.

    Args:
        region_presets: :attr:`~meshprovision.provisioning.detect_types.LiveConfig.region_presets`.

    Returns:
        One sentence per region that differs, sorted by region; ``()``
        when they agree or the device sent no map.
    """
    if not region_presets:
        return ()
    theirs = {name: group for name, group in region_presets.items() if name != _NO_REGION}
    lines = []
    for region in sorted(set(theirs) | set(REGION_BANDS)):
        if region not in REGION_BANDS:
            lines.append(f"{region}: the firmware has a plan for it, this build has none")
        elif region not in theirs:
            lines.append(f"{region}: this build has a plan for it, the firmware has none")
        else:
            line = _region_difference(region, theirs[region])
            if line is not None:
                lines.append(line)
    return tuple(lines)


def region_table_warning(inputs: PlanInputs) -> PlanWarning | None:
    """Report :func:`region_table_differences` as one plan warning.

    Args:
        inputs: The plan inputs.

    Returns:
        The warning, or ``None`` when there is nothing to report.
    """
    differences = region_table_differences(inputs.live.region_presets)
    if not differences:
        return None
    return PlanWarning(
        PlanWarningCode.REGION_TABLE_MISMATCH,
        "The device's own region table differs from this build's (the device is "
        f"authoritative for what it accepts): {' | '.join(differences)}",
        section="lora",
        field="region",
    )


_MAP_MAX_REGIONS: Final[int] = 38
"""``LoRaRegionPresetMap.region_groups``' size (``mesh.pb.h``, v2.8.3)."""

_MAP_MAX_GROUPS: Final[int] = 8
"""``LoRaRegionPresetMap.groups``' size (``mesh.pb.h``, v2.8.3)."""

_GROUP_MAX_PRESETS: Final[int] = 11
"""``LoRaPresetGroup.presets``' size (``mesh.pb.h``, v2.8.3)."""


def _map_may_be_truncated(offered: Mapping[str, RegionPresetGroup]) -> bool:
    """Whether the firmware may have left regions out of its map for lack of room.

    ``RadioInterface.cpp`` (v2.8.3) stops adding regions once
    ``region_groups`` is full and skips a region needing a new group once
    ``groups`` is (logging an error either way), so a full map cannot prove
    a region is missing. 2.8.3 fills 35 of 38 region slots.
    """
    return len(offered) >= _MAP_MAX_REGIONS or len(set(offered.values())) >= _MAP_MAX_GROUPS


def _offer_problem(inputs: PlanInputs) -> PlanConflictError | None:
    """Refuse a region or preset the device's own map says it does not run.

    Only when the map is certain: a full map (see :func:`_map_may_be_truncated`)
    or a full preset list may have dropped the very region or preset asked for.
    """
    offered = inputs.live.region_presets
    if not offered:
        return None
    lora = inputs.template.lora
    reported = inputs.live.firmware_version or "no firmware version"
    group = offered.get(lora.region)
    if group is None and _map_may_be_truncated(offered):
        return None
    if group is None:
        regions = ", ".join(sorted(name for name in offered if name != _NO_REGION))
        return PlanConflictError(
            f"lora.region {lora.region}: the device's firmware ({reported}) has no plan for "
            f"it and refuses the lora write; it offers {regions}.",
            field="lora.region",
            hint="Set one of the offered regions in the template, or update the firmware.",
        )
    if (
        lora.use_preset
        and lora.modem_preset
        and lora.modem_preset not in group.presets
        and len(group.presets) < _GROUP_MAX_PRESETS
    ):
        return PlanConflictError(
            f"lora.modem_preset {lora.modem_preset}: the device's firmware ({reported}) does "
            f"not run it in {lora.region} (it runs {', '.join(group.presets)}) and would run "
            f"{group.default_preset} in its place.",
            field="lora.modem_preset",
            hint=f"Set one of {', '.join(group.presets)} in the template.",
        )
    return None


def device_lora_refusal(inputs: PlanInputs, *, writes_lora: bool) -> PlanConflictError | None:
    """Refuse a ``lora`` write the device says it cannot run.

    Two checks, each only when certain: the board's radio cannot tune the
    template's region (:func:`~meshprovision.lora_radio.radio_band_problem`),
    or the firmware's own map (``FromRadio.region_presets``) lacks the
    template's region, or that region's group lacks its preset.

    Args:
        inputs: The plan inputs.
        writes_lora: Whether the plan writes the ``lora`` section.

    Returns:
        The refusal, or ``None``.
    """
    if not writes_lora:
        return None
    region = inputs.template.lora.region
    band = REGION_BANDS.get(region)
    if band is not None:
        problem = radio_band_problem(inputs.live.hw_model, wide_region=band.wide)
        if problem is not None:
            return PlanConflictError(
                f"lora.region {region}: {problem}; firmware 2.8 refuses the region "
                "(LORA_REGION_UNSUPPORTED_BY_RADIO) and drops the whole lora write.",
                field="lora.region",
                hint="Set a region this board's radio can tune in the template.",
            )
    return _offer_problem(inputs)

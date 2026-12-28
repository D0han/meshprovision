"""Tests for meshprovision.provisioning.plan_device and how build_plan uses it."""

from __future__ import annotations

import dataclasses
import json
from types import MappingProxyType

import pytest

from meshprovision.config.template import TemplateConfig, load_template_text
from meshprovision.db.node_record import NodeRecord
from meshprovision.errors import PlanConflictError
from meshprovision.lora_ota import lora_ota_support
from meshprovision.lora_radio import (
    SUB_GHZ_ONLY_HW_MODELS,
    WIDE_ONLY_HW_MODELS,
    radio_band_problem,
)
from meshprovision.lora_regions import REGION_BANDS
from meshprovision.provisioning import detect, plan_device
from meshprovision.provisioning.detect import LiveChannel, LiveConfig, RegionPresetGroup
from meshprovision.provisioning.plan import ChangePlan, PlanInputs, build_plan
from meshprovision.provisioning.plan_warnings import PlanWarningCode
from tests.unit.conftest import live_config_from_template, make_security

pytestmark = pytest.mark.unit

_PRIMARY = LiveChannel(index=0, default_key=True, position_precision=12)
_WRITES_LORA = {"lora": {"hop_limit": 5}}
_EU = ("EU_868", "EU_866", "EU_N_868")
_ID_A = "0011223344556677" * 2
_ID_B = "8899aabbccddeeff" * 2


def _firmware_map() -> dict[str, RegionPresetGroup]:
    """The map a firmware agreeing with this build sends (EU siblings advertise their union)."""
    eu_union = tuple(sorted(frozenset().union(*(REGION_BANDS[r].presets for r in _EU))))
    return {
        name: RegionPresetGroup(
            presets=eu_union if name in _EU else tuple(sorted(band.presets)),
            default_preset=band.default_preset,
            licensed_only=band.licensed_only,
        )
        for name, band in REGION_BANDS.items()
    }


def _template(body: str = "") -> TemplateConfig:
    return load_template_text("version: 1\n" + body)


def _live(template: TemplateConfig, **changes: object) -> LiveConfig:
    live = live_config_from_template(
        template,
        firmware_version="2.8.3.65961e2",
        security=make_security(),
        section_overrides=_WRITES_LORA,
        channels=(_PRIMARY,),
    )
    return dataclasses.replace(live, **changes)  # type: ignore[arg-type]


def _plan(
    template: TemplateConfig, live: LiveConfig, *, db_entry: NodeRecord | None = None
) -> ChangePlan:
    return build_plan(
        PlanInputs(
            live=live,
            template=template,
            db_entry=db_entry,
            state=detect.NodeState.PROVISIONED,
        )
    )


# --- region table cross-check -------------------------------------------------


def test_a_device_table_equal_to_ours_has_no_differences() -> None:
    assert plan_device.region_table_differences(MappingProxyType(_firmware_map())) == ()


def test_no_map_means_no_differences() -> None:
    assert plan_device.region_table_differences(None) == ()


def test_each_kind_of_difference_is_reported_by_region() -> None:
    table = _firmware_map()
    table["US"] = dataclasses.replace(table["US"], presets=("LONG_FAST", "TINY_FAST"))
    table["JP"] = dataclasses.replace(table["JP"], default_preset="SHORT_FAST")
    table["ITU1_2M"] = dataclasses.replace(table["ITU1_2M"], licensed_only=False)
    del table["KR"]
    table["99"] = RegionPresetGroup(presets=("LONG_FAST",), default_preset="LONG_FAST")
    table["UNSET"] = RegionPresetGroup(presets=("LONG_FAST",), default_preset="LONG_FAST")

    lines = plan_device.region_table_differences(table)

    assert lines[0] == "99: the firmware has a plan for it, this build has none"
    assert any(
        line.startswith("US: the firmware also runs TINY_FAST; the firmware does not run")
        for line in lines
    )
    assert "JP: its default preset is SHORT_FAST, not LONG_FAST" in lines
    assert "ITU1_2M: the firmware does not require a licensed owner" in lines
    assert "KR: this build has a plan for it, the firmware has none" in lines
    assert not any(line.startswith("UNSET") for line in lines)


def test_a_differing_table_is_a_plan_warning_and_a_json_key() -> None:
    template = _template()
    table = _firmware_map()
    table["JP"] = dataclasses.replace(table["JP"], default_preset="SHORT_FAST")

    plan = _plan(template, _live(template, region_presets=MappingProxyType(table)))

    codes = [w.code for w in plan.warnings]
    assert PlanWarningCode.REGION_TABLE_MISMATCH in codes
    document = plan.to_json_dict()
    assert document["region_table_differences"] == [
        "JP: its default preset is SHORT_FAST, not LONG_FAST"
    ]
    json.dumps(document)


# --- region and preset the device does not offer ------------------------------


def test_a_region_the_device_does_not_offer_is_refused() -> None:
    template = _template("lora:\n  region: EU_868\n")
    table = _firmware_map()
    del table["EU_868"]

    with pytest.raises(PlanConflictError, match="has no plan for it") as exc_info:
        _plan(template, _live(template, region_presets=MappingProxyType(table)))

    assert exc_info.value.field == "lora.region"


def test_a_preset_the_device_does_not_run_in_the_region_is_refused() -> None:
    template = _template("lora:\n  region: US\n  modem_preset: LONG_SLOW\n")
    table = _firmware_map()
    table["US"] = dataclasses.replace(table["US"], presets=("LONG_FAST", "MEDIUM_FAST"))

    with pytest.raises(PlanConflictError, match="does not run it in US") as exc_info:
        _plan(template, _live(template, region_presets=MappingProxyType(table)))

    assert exc_info.value.field == "lora.modem_preset"
    assert "LONG_FAST, MEDIUM_FAST" in (exc_info.value.hint or "")


def test_a_full_region_map_never_refuses_a_missing_region() -> None:
    """check2 #6: a full map (38 region slots) may have left the region out."""
    template = _template("lora:\n  region: EU_868\n")
    table = _firmware_map()
    del table["EU_868"]
    filler = table["US"]
    for index in range(38 - len(table)):
        table[f"FUTURE_{index}"] = filler
    assert len(table) == 38

    _plan(template, _live(template, region_presets=MappingProxyType(table)))


def test_a_map_with_every_group_slot_used_never_refuses_a_missing_region() -> None:
    template = _template("lora:\n  region: EU_868\n")
    table = _firmware_map()
    del table["EU_868"]
    presets = table["US"].presets
    for index, default in enumerate(presets[:8]):
        table[f"FUTURE_{index}"] = RegionPresetGroup(
            presets=presets, default_preset=default, licensed_only=True
        )
    assert len(set(table.values())) >= 8

    _plan(template, _live(template, region_presets=MappingProxyType(table)))


def test_an_offered_region_and_preset_pass() -> None:
    template = _template("lora:\n  region: EU_868\n  modem_preset: LONG_FAST\n")

    plan = _plan(template, _live(template, region_presets=MappingProxyType(_firmware_map())))

    assert PlanWarningCode.REGION_TABLE_MISMATCH not in [w.code for w in plan.warnings]


def test_no_map_refuses_nothing() -> None:
    template = _template("lora:\n  region: EU_868\n")

    _plan(template, _live(template, region_presets=None))


# --- radio band ---------------------------------------------------------------


@pytest.mark.parametrize("hw_model", sorted(SUB_GHZ_ONLY_HW_MODELS))
def test_a_2_4_ghz_region_on_a_sub_ghz_board_is_refused(hw_model: str) -> None:
    template = _template("lora:\n  region: LORA_24\n")

    with pytest.raises(PlanConflictError, match=r"cannot tune 2\.4 GHz") as exc_info:
        _plan(template, _live(template, hw_model=hw_model))

    assert exc_info.value.field == "lora.region"


def test_a_sub_ghz_region_on_an_sx1280_only_board_is_refused() -> None:
    template = _template("lora:\n  region: EU_868\n")

    with pytest.raises(PlanConflictError, match=r"cannot tune below 2\.4 GHz"):
        _plan(template, _live(template, hw_model="BETAFPV_2400_TX"))


@pytest.mark.parametrize(
    ("hw_model", "region"),
    [
        pytest.param("TLORA_T3_S3", "LORA_24", id="mixed-radio-board"),
        pytest.param("", "LORA_24", id="unknown-board"),
        pytest.param("RAK4631", "EU_868", id="sub-ghz-on-sub-ghz"),
        pytest.param("BETAFPV_2400_TX", "LORA_24", id="wide-on-wide"),
    ],
)
def test_a_board_that_may_tune_the_region_is_not_refused(hw_model: str, region: str) -> None:
    template = _template(f"lora:\n  region: {region}\n")

    _plan(template, _live(template, hw_model=hw_model))


def test_radio_problem_needs_the_lora_write() -> None:
    template = _template("lora:\n  region: LORA_24\n")
    inputs = PlanInputs(
        live=_live(template, hw_model="RAK4631"),
        template=template,
        state=detect.NodeState.PROVISIONED,
    )

    assert plan_device.device_lora_refusal(inputs, writes_lora=False) is None
    assert radio_band_problem("RAK4631", wide_region=False) is None


# --- hardware id ----------------------------------------------------------------


def test_a_changed_hardware_id_is_a_warning_and_the_new_id_is_recorded() -> None:
    template = _template()
    row = NodeRecord(node_id="a0cb5cc4", device_id=_ID_A)
    live = _live(template, device_id=_ID_B)
    live = dataclasses.replace(live, node_id=row.node)

    plan = _plan(template, live, db_entry=row)

    warning = next(w for w in plan.warnings if w.code is PlanWarningCode.DEVICE_ID_CHANGED)
    assert _ID_A in warning.message
    assert _ID_B in warning.message
    assert plan.to_record().device_id == _ID_B
    assert plan.to_json_dict()["device_id"] == _ID_B


@pytest.mark.parametrize(
    ("recorded", "reported"),
    [
        pytest.param(_ID_A, _ID_A, id="same"),
        pytest.param(_ID_A, "", id="device-reports-none"),
        pytest.param("", _ID_B, id="never-recorded"),
    ],
)
def test_no_hardware_warning_without_two_known_differing_ids(recorded: str, reported: str) -> None:
    template = _template()
    row = NodeRecord(node_id="a0cb5cc4", device_id=recorded)
    live = dataclasses.replace(_live(template, device_id=reported), node_id=row.node)

    plan = _plan(template, live, db_entry=row)

    assert PlanWarningCode.DEVICE_ID_CHANGED not in [w.code for w in plan.warnings]
    assert plan.to_record().device_id == (reported or recorded)


def test_a_native_node_s_changed_hardware_id_is_not_a_warning() -> None:
    """check2 #3: a native id is recorded, never compared."""
    template = _template()
    row = NodeRecord(node_id="a0cb5cc4", device_id=_ID_A)
    live = dataclasses.replace(
        _live(template, device_id=_ID_B), node_id=row.node, hw_model="PORTDUINO"
    )

    plan = _plan(template, live, db_entry=row)

    assert PlanWarningCode.DEVICE_ID_CHANGED not in [w.code for w in plan.warnings]
    assert plan.to_record().device_id == _ID_B


# --- R81 T1-T4, T6: boundaries and every listed board -----------------------------

_SUB_GHZ_ONLY = (
    "RAK4631",
    "HELTEC_V3",
    "HELTEC_WSL_V3",
    "HELTEC_MESH_NODE_T114",
    "T_ECHO",
    "TBEAM",
    "TRACKER_T1000_E",
)


def _refusal(
    template: TemplateConfig,
    table: dict[str, RegionPresetGroup] | None = None,
    *,
    hw_model: str = "",
) -> PlanConflictError | None:
    inputs = PlanInputs(
        live=_live(
            template,
            hw_model=hw_model,
            region_presets=MappingProxyType(table) if table is not None else None,
        ),
        template=template,
        state=detect.NodeState.PROVISIONED,
    )
    return plan_device.device_lora_refusal(inputs, writes_lora=True)


def _with_lora(template: TemplateConfig, **fields: object) -> TemplateConfig:
    """Set lora fields past the template's own validation."""
    return template.model_copy(update={"lora": template.lora.model_copy(update=fields)})


@pytest.mark.parametrize("hw_model", _SUB_GHZ_ONLY)
def test_every_sub_ghz_only_board_is_refused_2_4_ghz_and_takes_sub_ghz(hw_model: str) -> None:
    """T1: a board dropped from the list would let firmware 2.8 drop the lora write."""
    wide = _refusal(_template("lora:\n  region: LORA_24\n"), hw_model=hw_model)
    sub_ghz = _refusal(_template("lora:\n  region: EU_868\n"), hw_model=hw_model)

    assert wide is not None
    assert f"a {hw_model} has a sub-GHz radio only" in wide.message
    assert sub_ghz is None


@pytest.mark.parametrize("hw_model", ["BETAFPV_2400_TX"])
def test_every_wide_only_board_is_refused_sub_ghz_and_takes_2_4_ghz(hw_model: str) -> None:
    sub_ghz = _refusal(_template("lora:\n  region: EU_868\n"), hw_model=hw_model)
    wide = _refusal(_template("lora:\n  region: LORA_24\n"), hw_model=hw_model)

    assert sub_ghz is not None
    assert f"a {hw_model} has a 2.4 GHz (SX128x) radio only" in sub_ghz.message
    assert wide is None


def test_the_board_lists_are_exactly_the_verified_ones() -> None:
    assert frozenset(_SUB_GHZ_ONLY) == SUB_GHZ_ONLY_HW_MODELS
    assert frozenset({"BETAFPV_2400_TX"}) == WIDE_ONLY_HW_MODELS


def test_an_unlisted_board_is_refused_neither_band() -> None:
    for region in ("LORA_24", "EU_868"):
        assert _refusal(_template(f"lora:\n  region: {region}\n"), hw_model="HELTEC_V4") is None


def _groups(count: int) -> dict[str, RegionPresetGroup]:
    """``count`` regions, each in a group of its own (a distinct default preset)."""
    return {
        f"R{index}": RegionPresetGroup(presets=("LONG_FAST",), default_preset=f"P{index}")
        for index in range(count)
    }


@pytest.mark.parametrize(("groups", "refused"), [(7, True), (8, False)])
def test_a_missing_region_is_refused_below_eight_groups_only(groups: int, refused: bool) -> None:
    """T2: at 8 groups the firmware may have skipped the region for lack of a slot."""
    table = _groups(groups)
    assert len(table) < 38

    error = _refusal(_template("lora:\n  region: EU_868\n"), table)

    assert (error is not None) is refused


def _us_presets(count: int) -> dict[str, RegionPresetGroup]:
    table = _firmware_map()
    presets = tuple(f"FUTURE_{index}" for index in range(count))
    table["US"] = dataclasses.replace(table["US"], presets=presets)
    return table


@pytest.mark.parametrize(("presets", "refused"), [(10, True), (11, False)])
def test_a_missing_preset_is_refused_below_eleven_presets_only(presets: int, refused: bool) -> None:
    """T3: a full list of 11 may have dropped the very preset asked for."""
    template = _template("lora:\n  region: US\n  modem_preset: LONG_SLOW\n")

    error = _refusal(template, _us_presets(presets))

    assert (error is not None) is refused


@pytest.mark.parametrize(
    "fields",
    [
        pytest.param({"use_preset": False}, id="preset-not-used"),
        pytest.param({"modem_preset": ""}, id="no-preset"),
    ],
)
def test_a_preset_not_used_is_never_checked(fields: dict[str, object]) -> None:
    """T4: a custom-radio template does not run its modem_preset."""
    template = _with_lora(_template("lora:\n  region: US\n  modem_preset: LONG_SLOW\n"), **fields)

    assert _refusal(template, _us_presets(2)) is None


def test_a_region_this_build_has_no_band_for_is_not_a_crash() -> None:
    """T6: REGION_BANDS lacks it, so the radio check is skipped, never a KeyError/None access."""
    template = _with_lora(_template(), region="FUTURE_REGION")

    assert _refusal(template, hw_model="RAK4631") is None


@pytest.mark.parametrize(
    ("reported", "recorded", "expected"),
    [
        (("rak4631-tiny-router", "0.9.2"), ("rak4631", "0.6.1"), ("rak4631-tiny-router", "0.9.2")),
        (("", ""), ("rak4631", "0.6.1"), ("rak4631", "0.6.1")),
        (("rak4631", ""), ("", "0.6.1"), ("rak4631", "0.6.1")),
    ],
    ids=["replaced", "blank-keeps", "each-on-its-own"],
)
def test_the_plan_records_the_firmware_build_and_a_blank_never_erases(
    reported: tuple[str, str],
    recorded: tuple[str, str],
    expected: tuple[str, str],
) -> None:
    template = _template()
    row = NodeRecord(node_id="a0cb5cc4", build_env=recorded[0], bootloader_version=recorded[1])
    live = dataclasses.replace(
        _live(template), node_id=row.node, build_env=reported[0], bootloader_version=reported[1]
    )

    plan = _plan(template, live, db_entry=row)

    record = plan.to_record()
    assert (record.build_env, record.bootloader_version) == expected
    document = plan.to_json_dict()
    assert document["build_env"] == (reported[0] or None)
    assert document["bootloader_version"] == (reported[1] or None)
    support = lora_ota_support(reported[0])
    assert document["lora_ota"] == support

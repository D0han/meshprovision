"""Tests for meshprovision.provisioning.plan_device and how build_plan uses it."""

from __future__ import annotations

import dataclasses
import json
from types import MappingProxyType

import pytest

from meshprovision.config.template import TemplateConfig, load_template_text
from meshprovision.db.node_record import NodeRecord
from meshprovision.errors import PlanConflictError
from meshprovision.lora_radio import SUB_GHZ_ONLY_HW_MODELS, radio_band_problem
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

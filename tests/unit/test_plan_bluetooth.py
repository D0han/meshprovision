"""Tests for meshprovision.provisioning.plan_bluetooth."""

from __future__ import annotations

import pytest

from meshprovision.config.template import TemplateConfig
from meshprovision.provisioning import detect
from meshprovision.provisioning.plan import PlanInputs, build_plan
from tests.unit.conftest import live_config_from_template, make_security

pytestmark = pytest.mark.unit


def _pin_warnings(pin: str, *, hw_model: str, firmware: str) -> list[str]:
    template = TemplateConfig()
    live = live_config_from_template(
        template, hw_model=hw_model, firmware_version=firmware, security=make_security(empty=True)
    )
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        ble_pin=pin,
    )
    return [w.message for w in build_plan(inputs).warnings if w.code == "ble_pin_unusable"]


@pytest.mark.parametrize("firmware", ["2.6.0", "2.7.26", "2.8.2"])
def test_a_leading_zero_pin_on_nrf52_before_2_8_3_warns(firmware: str) -> None:
    messages = _pin_warnings("012345", hw_model="RAK4631", firmware=firmware)

    assert len(messages) == 1
    assert "012345" not in messages[0]
    assert "2.8.3" in messages[0]


@pytest.mark.parametrize(
    ("pin", "hw_model", "firmware"),
    [
        pytest.param("012345", "RAK4631", "2.8.3", id="fixed-firmware"),
        pytest.param("123456", "RAK4631", "2.8.2", id="no-leading-zero"),
        pytest.param("012345", "HELTEC_V3", "2.8.2", id="esp32"),
        pytest.param("012345", "TOTALLY_MADE_UP_BOARD", "2.8.2", id="unknown-chipset"),
        pytest.param("012345", "RAK4631", "", id="unknown-firmware"),
    ],
)
def test_no_pin_warning_unless_certain(pin: str, hw_model: str, firmware: str) -> None:
    assert _pin_warnings(pin, hw_model=hw_model, firmware=firmware) == []

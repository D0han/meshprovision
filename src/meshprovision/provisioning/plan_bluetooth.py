"""The Bluetooth fixed-PIN part of a plan, and the PIN nRF52 firmware cannot use.

Split out of :mod:`~meshprovision.provisioning.plan`, under the same
purity contract: no I/O, no device access, and nothing from
``meshtastic``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from meshprovision.chipsets import Chipset, chipset_for_hw_model
from meshprovision.firmware import parse_firmware_version
from meshprovision.provisioning import detect
from meshprovision.provisioning.plan_diff import values_equal
from meshprovision.provisioning.plan_types import FieldChange, SectionChange
from meshprovision.provisioning.plan_warnings import PlanWarning, PlanWarningCode

if TYPE_CHECKING:
    from meshprovision.provisioning.plan_types import PlanInputs

__all__ = ["ble_pin_leading_zero_warning", "plan_bluetooth_section"]

_NRF52_PADS_PIN: Final[tuple[int, int, int]] = (2, 8, 3)
"""The first nRF52 firmware that zero-pads a fixed PIN for ``setPIN()`` (0754d4eef)."""


def plan_bluetooth_section(inputs: PlanInputs) -> SectionChange | None:
    """Diff the Bluetooth fixed-PIN fields (step 5).

    Args:
        inputs: The plan inputs.

    Returns:
        ``None`` when ``inputs.ble_pin`` is ``None`` or nothing differs;
        otherwise a ``"bluetooth"`` :class:`SectionChange` whose
        ``fixed_pin`` :class:`FieldChange` always has ``secret=True``.
    """
    if inputs.ble_pin is None:
        return None
    live = inputs.live
    desired_fields: dict[str, object] = {
        "enabled": True,
        "mode": "FIXED_PIN",
        "fixed_pin": int(inputs.ble_pin),
    }
    changes: list[FieldChange] = []
    for field_name, desired_value in desired_fields.items():
        current_value = live.value("bluetooth", field_name)
        if not values_equal(current_value, desired_value):
            changes.append(
                FieldChange(
                    section="bluetooth",
                    field=field_name,
                    current=current_value,
                    desired=desired_value,
                    secret=("bluetooth", field_name) in detect.SECRET_FIELDS,
                )
            )
    if not changes:
        return None
    return SectionChange(
        section="bluetooth", kind=live.kind_of("bluetooth"), changes=tuple(changes)
    )


def ble_pin_leading_zero_warning(inputs: PlanInputs) -> PlanWarning | None:
    """Warn that an nRF52 node before firmware 2.8.3 cannot pair with this PIN.

    ``NRF52Bluetooth.cpp`` from 2.6.0 to 2.8.2 passes
    ``std::to_string(fixed_pin)`` to Bluefruit's ``setPIN()``, which needs
    exactly 6 characters: a PIN below 100000 loses its leading zero, the
    call fails and the SoftDevice pairs with a random passkey instead.
    2.8.3 zero-pads it (0754d4eef). Only raised when certain: a known
    nRF52840 board and a parseable version below 2.8.3. The PIN is never
    put in the message.

    Args:
        inputs: The plan inputs.

    Returns:
        A ``ble_pin_unusable`` warning, or ``None``.
    """
    pin = inputs.ble_pin
    if pin is None or not pin.startswith("0"):
        return None
    version = parse_firmware_version(inputs.live.firmware_version)
    if version is None or version >= _NRF52_PADS_PIN:
        return None
    if chipset_for_hw_model(inputs.live.hw_model) is not Chipset.NRF52840:
        return None
    return PlanWarning(
        PlanWarningCode.BLE_PIN_UNUSABLE,
        f"This node's BLE PIN starts with 0, and nRF52 firmware before 2.8.3 (this node "
        f"reports {inputs.live.firmware_version}) drops the leading zero and pairs with a "
        "random passkey instead, so the PIN in the database cannot pair. Update the "
        "firmware to 2.8.3 or later, or clear the row's ble_pin so the next run writes a "
        "new one.",
        section="bluetooth",
        field="fixed_pin",
    )

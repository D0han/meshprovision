"""A refused profile backup names the section, never the value it could not read.

protobuf's ``ParseError`` quotes the offending value, and a profile's
values include the Wi-Fi password, the MQTT password and the fixed
Bluetooth PIN, so neither its text nor the exception itself (as a
``__cause__`` a DEBUG traceback would print) may reach the operator.
"""

from __future__ import annotations

import traceback

import pytest

from meshprovision.errors import BackupParseError
from meshprovision.provisioning import backup

pytestmark = pytest.mark.unit

_MARKER = "marker-not-for-logs"


def _refusal(text: str) -> BackupParseError:
    with pytest.raises(BackupParseError) as excinfo:
        backup.parse_profile_yaml(f"owner: x\n{text}", source="p.yaml")
    return excinfo.value


@pytest.mark.parametrize(
    ("text", "section"),
    [
        (f"config:\n  network:\n    - wifiPsk: {_MARKER}\n", "config.network"),
        (f"module_config:\n  mqtt:\n    - password: {_MARKER}\n", "module_config.mqtt"),
        (f"config:\n  network: {_MARKER}\n", "config.network"),
    ],
    ids=["list_network", "list_mqtt", "scalar_network"],
)
def test_a_subsection_that_is_not_a_mapping_is_refused_by_name(text: str, section: str) -> None:
    error = _refusal(text)

    assert f"'{section}' must be a mapping" in str(error)
    assert _MARKER not in str(error)
    assert error.__cause__ is None


@pytest.mark.parametrize(
    ("text", "section"),
    [
        (f"config:\n  bluetooth:\n    fixedPin: {_MARKER}\n", "config.bluetooth"),
        (f"module_config:\n  mqtt:\n    password: [{_MARKER}]\n", "module_config.mqtt"),
        (f"config:\n  security:\n    privateKey: [{_MARKER}]\n", "config.security"),
    ],
    ids=["non_numeric_fixed_pin", "list_mqtt_password", "list_private_key"],
)
def test_a_value_of_the_wrong_type_names_its_section_only(text: str, section: str) -> None:
    error = _refusal(text)

    assert f"invalid '{section}' section" in str(error)
    rendered = "".join(traceback.format_exception(error))
    assert _MARKER not in rendered
    assert error.__cause__ is None
    assert error.__suppress_context__


def test_a_null_subsection_still_loads() -> None:
    profile = backup.parse_profile_yaml("owner: x\nconfig:\n  network:\n", source="p.yaml")

    assert profile.long_name == "x"

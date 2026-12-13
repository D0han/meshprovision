"""Tests for the per-section device writers: BLE PIN, apply_field, write_section, channel 0."""

from __future__ import annotations

import errno
from collections.abc import Callable

import pytest
from meshtastic.protobuf import channel_pb2, config_pb2, localonly_pb2

from meshprovision.crypto.keys import generate_keypair
from meshprovision.errors import (
    EnumMappingError,
    PlanConflictError,
    ProvisioningError,
)
from meshprovision.provisioning import detect, device_write, plan
from meshprovision.provisioning.apply import (
    apply_field,
    generate_ble_pin,
    write_default_channel,
    write_section,
)
from meshprovision.provisioning.device_write import _firmware_keeps_rest_of_security
from meshprovision.provisioning.plan import (
    FieldChange,
    SectionChange,
)
from meshprovision.provisioning.plan_admin_keys import KeyPlan
from tests.unit.apply_fakes import (
    FakeIfaceForApply,
    FakeIfaceRaisesOnWrite,
)

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# generate_ble_pin.
# ---------------------------------------------------------------------------


def test_generate_ble_pin_lowest_draw_has_no_leading_zero() -> None:
    """nRF52 firmware before 2.8.3 cannot pair with a PIN below 100000."""
    pin = generate_ble_pin(rng=lambda _bound: 0)
    assert pin == "100000"


def test_generate_ble_pin_draws_once_from_every_six_digit_pin() -> None:
    bounds: list[int] = []

    def rng(bound: int) -> int:
        bounds.append(bound)
        return bound - 1

    pin = generate_ble_pin(rng=rng)

    assert bounds == [900000]
    assert pin == "999999"


def test_generate_ble_pin_real_calls_are_six_digits() -> None:
    for _ in range(200):
        pin = generate_ble_pin()
        assert len(pin) == 6
        assert pin.isdigit()
        assert pin[0] != "0"


# ---------------------------------------------------------------------------
# apply_field.
# ---------------------------------------------------------------------------


def _local_config() -> localonly_pb2.LocalConfig:
    return localonly_pb2.LocalConfig()


def test_apply_field_enum_by_name() -> None:
    msg = _local_config().device
    apply_field(msg, "role", "ROUTER")
    assert msg.role == 2


def test_apply_field_unknown_enum_name_raises() -> None:
    msg = _local_config().device
    with pytest.raises(EnumMappingError) as exc_info:
        apply_field(msg, "role", "NOT_A_ROLE")
    assert exc_info.value.known


def test_apply_field_numeric_string_into_int_field() -> None:
    msg = _local_config().lora
    apply_field(msg, "hop_limit", "5")
    assert msg.hop_limit == 5


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("not-a-number", id="letters"),
        pytest.param("--5", id="double-minus"),
        pytest.param("\u00b2", id="superscript-two"),
        pytest.param("\u0663", id="arabic-indic-three"),
        pytest.param("-", id="minus-only"),
    ],
)
def test_apply_field_bad_numeric_string_raises(value: str) -> None:
    msg = _local_config().lora
    with pytest.raises(PlanConflictError):
        apply_field(msg, "hop_limit", value)


def test_apply_field_out_of_range_int_raises_plan_conflict_not_value_error() -> None:
    """Protobuf's own range check raises a bare ValueError -- must be converted.

    node_info_broadcast_secs is one of several config/template_sections.py fields
    declared with only a lower bound (``ge=0``), so an operator typo with
    an extra digit reaches this call unvalidated by pydantic.
    """
    msg = _local_config().device
    with pytest.raises(PlanConflictError) as exc_info:
        apply_field(msg, "node_info_broadcast_secs", 99999999999)
    assert "node_info_broadcast_secs" in str(exc_info.value)


def test_apply_field_bool_int_float_str_bytes() -> None:
    msg = _local_config().lora
    apply_field(msg, "tx_enabled", False)
    assert msg.tx_enabled is False
    apply_field(msg, "hop_limit", 4)
    assert msg.hop_limit == 4
    apply_field(msg, "frequency_offset", 1.5)
    assert msg.frequency_offset == pytest.approx(1.5)

    security_msg = _local_config().security
    apply_field(security_msg, "public_key", bytes(range(32)))
    assert bytes(security_msg.public_key) == bytes(range(32))


def test_apply_field_unknown_field_raises() -> None:
    msg = _local_config().device
    with pytest.raises(PlanConflictError):
        apply_field(msg, "not_a_real_field", "x")


def test_apply_field_unsupported_type_raises() -> None:
    msg = _local_config().device
    with pytest.raises(PlanConflictError):
        apply_field(msg, "role", object())


def test_write_section_unknown_section_raises() -> None:
    iface = FakeIfaceForApply()
    change = SectionChange(section="not_a_real_section", kind=detect.SectionKind.CONFIG, changes=())
    with pytest.raises(PlanConflictError):
        write_section(iface, change)  # type: ignore[arg-type]


def test_write_section_regenerate_without_a_keypair_raises() -> None:
    """`write_section`'s own regenerate+keypair=None guard, called directly.

    `apply_plan` never triggers this in practice -- it always resolves a
    keypair before calling write_section when key_plan.regenerate is set
    -- but write_section is `__all__`-exported and this internal
    consistency check has its own error message/type worth pinning down
    directly, the same way the unknown-section guard just above is.
    """
    iface = FakeIfaceForApply()
    change = SectionChange(section="security", kind=detect.SectionKind.CONFIG, changes=())
    key_plan = KeyPlan(regenerate=True)

    with pytest.raises(PlanConflictError, match="fresh keypair"):
        write_section(iface, change, key_plan=key_plan, keypair=None)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# write_default_channel.
# ---------------------------------------------------------------------------


def test_write_default_channel_applies_fields_and_calls_write_channel() -> None:
    iface = FakeIfaceForApply()
    change = SectionChange(
        section="default_channel",
        kind=detect.SectionKind.CHANNEL,
        changes=(
            FieldChange(
                section="default_channel", field="position_precision", current=0, desired=12
            ),
            FieldChange(section="default_channel", field="is_muted", current=False, desired=True),
        ),
    )

    write_default_channel(iface, change)  # type: ignore[arg-type]

    channel = iface.localNode.channels[0]
    assert channel.settings.module_settings.position_precision == 12
    assert channel.settings.module_settings.is_muted is True
    assert iface.localNode.written_sections == ["default_channel"]


def test_write_default_channel_no_primary_channel_raises() -> None:
    iface = FakeIfaceForApply()
    iface.localNode.channels = []
    change = SectionChange(
        section="default_channel",
        kind=detect.SectionKind.CHANNEL,
        changes=(
            FieldChange(
                section="default_channel", field="position_precision", current=0, desired=12
            ),
        ),
    )

    with pytest.raises(PlanConflictError, match="not available") as exc_info:
        write_default_channel(iface, change)  # type: ignore[arg-type]

    assert exc_info.value.field == "default_channel"
    assert iface.localNode.written_sections == []


def test_write_default_channel_disabled_primary_channel_raises_before_any_write() -> None:
    """A DISABLED channel 0 is refused pre-I/O and left exactly as it was.

    ``writeChannel(0)`` sends the whole channel, so writing a disabled
    one (the library's placeholder role) would overwrite the device's
    primary channel with a near-empty one.
    """
    iface = FakeIfaceForApply()
    iface.localNode.channels[0].role = channel_pb2.Channel.Role.DISABLED
    pre_call = channel_pb2.Channel()
    pre_call.CopyFrom(iface.localNode.channels[0])
    change = SectionChange(
        section="default_channel",
        kind=detect.SectionKind.CHANNEL,
        changes=(
            FieldChange(
                section="default_channel", field="position_precision", current=0, desired=12
            ),
        ),
    )

    with pytest.raises(PlanConflictError, match="disabled") as exc_info:
        write_default_channel(iface, change)  # type: ignore[arg-type]

    assert exc_info.value.field == "default_channel"
    assert iface.localNode.channels[0] == pre_call
    assert iface.localNode.written_sections == []


def test_write_default_channel_refuses_exactly_what_detect_reads_as_absent() -> None:
    """The write path and detect agree on which channel 0 has no settings to write.

    Round 39 E39-2: detect read a DISABLED channel 0 as ``{}`` while the
    write path only refused a missing one -- so the plan kept proposing
    a write that clobbered the channel and never verified.
    """
    change = SectionChange(section="default_channel", kind=detect.SectionKind.CHANNEL, changes=())
    seen: dict[str, tuple[bool, bool]] = {}
    for role in (None, *channel_pb2.Channel.Role.values()):
        iface = FakeIfaceForApply()
        if role is None:
            iface.localNode.channels = []
        else:
            iface.localNode.channels[0].role = role  # type: ignore[assignment]
        reads_absent = detect.read_live_config(iface).default_channel == {}  # type: ignore[arg-type]
        try:
            write_default_channel(iface, change)  # type: ignore[arg-type]
        except PlanConflictError:
            refused = True
        else:
            refused = False
        seen["absent" if role is None else channel_pb2.Channel.Role.Name(role)] = (
            reads_absent,
            refused,
        )

    assert seen == {
        "absent": (True, True),
        "DISABLED": (True, True),
        "PRIMARY": (False, False),
        "SECONDARY": (False, False),
    }


def test_write_default_channel_rejected_field_restores_snapshot() -> None:
    iface = FakeIfaceForApply()
    change = SectionChange(
        section="default_channel",
        kind=detect.SectionKind.CHANNEL,
        changes=(
            FieldChange(
                section="default_channel", field="not_a_real_field", current=None, desired=1
            ),
        ),
    )
    pre_call = channel_pb2.ModuleSettings()
    pre_call.CopyFrom(iface.localNode.channels[0].settings.module_settings)

    with pytest.raises(PlanConflictError):
        write_default_channel(iface, change)  # type: ignore[arg-type]

    assert iface.localNode.channels[0].settings.module_settings == pre_call
    assert iface.localNode.written_sections == []


def test_write_default_channel_wraps_every_device_io_error(
    device_io_error: Callable[[], BaseException],
) -> None:
    exc = device_io_error()
    iface = FakeIfaceRaisesOnWrite(exc)
    change = SectionChange(section="default_channel", kind=detect.SectionKind.CHANNEL, changes=())

    with pytest.raises(ProvisioningError) as exc_info:
        write_default_channel(iface, change)  # type: ignore[arg-type]

    assert exc_info.value.__cause__ is exc


def test_write_default_channel_failed_write_restores_snapshot() -> None:
    """A failed writeChannel must not leave staged values the device never accepted."""
    iface = FakeIfaceRaisesOnWrite(OSError(errno.EIO, "simulated I/O failure"))
    change = SectionChange(
        section="default_channel",
        kind=detect.SectionKind.CHANNEL,
        changes=(
            FieldChange(
                section="default_channel", field="position_precision", current=0, desired=12
            ),
        ),
    )
    pre_call = channel_pb2.ModuleSettings()
    pre_call.CopyFrom(iface.localNode.channels[0].settings.module_settings)

    with pytest.raises(ProvisioningError):
        write_default_channel(iface, change)  # type: ignore[arg-type]

    assert iface.localNode.written_sections == ["default_channel"]
    assert iface.localNode.channels[0].settings.module_settings == pre_call


# ---------------------------------------------------------------------------
# Device I/O exceptions besides OSError/RuntimeError (BLE, MeshInterface, ...)
# must be caught and converted, never escape as a raw traceback.
# ---------------------------------------------------------------------------


def test_write_section_wraps_every_device_io_error(
    device_io_error: Callable[[], BaseException],
) -> None:
    exc = device_io_error()
    iface = FakeIfaceRaisesOnWrite(exc)
    change = SectionChange(section="device", kind=detect.SectionKind.CONFIG, changes=())

    with pytest.raises(ProvisioningError) as exc_info:
        write_section(iface, change)  # type: ignore[arg-type]

    assert exc_info.value.__cause__ is exc


def test_write_section_does_not_swallow_a_programming_error() -> None:
    """Pins the module's "no broad except" discipline against a future regression."""
    iface = FakeIfaceRaisesOnWrite(ZeroDivisionError("boom"))
    change = SectionChange(section="device", kind=detect.SectionKind.CONFIG, changes=())

    with pytest.raises(ZeroDivisionError):
        write_section(iface, change)  # type: ignore[arg-type]


def test_write_section_security_keeps_admin_keys_the_plan_does_not_change() -> None:
    """A security write for another field must never touch the device's admin keys."""
    iface = FakeIfaceForApply()
    held = (b"\x11" * 32, b"\x22" * 32)
    iface.localNode.localConfig.security.admin_key.extend(held)
    change = SectionChange(
        section="security",
        kind=detect.SectionKind.CONFIG,
        changes=(
            FieldChange(section="security", field="serial_enabled", current=True, desired=False),
        ),
    )

    write_section(iface, change, key_plan=KeyPlan())  # type: ignore[arg-type]

    assert tuple(iface.localNode.localConfig.security.admin_key) == held
    assert iface.localNode.localConfig.security.serial_enabled is False


_NEW_PRIVATE_KEY = b"\x33" * 32


def _security(**fields: object) -> config_pb2.Config.SecurityConfig:
    return config_pb2.Config.SecurityConfig(**fields)


@pytest.mark.parametrize(
    ("sent", "expected"),
    [
        pytest.param(_security(private_key=_NEW_PRIVATE_KEY), True, id="bare-rotation"),
        pytest.param(
            _security(private_key=b"\x11" * 32), False, id="same-private-key-as-the-device"
        ),
        pytest.param(_security(private_key=b"\x33" * 31), False, id="short-private-key"),
        pytest.param(
            _security(private_key=_NEW_PRIVATE_KEY, admin_key=[b"\x44" * 32]),
            False,
            id="admin-key",
        ),
        pytest.param(_security(private_key=_NEW_PRIVATE_KEY, is_managed=True), False, id="managed"),
        pytest.param(
            _security(private_key=_NEW_PRIVATE_KEY, serial_enabled=True), False, id="serial-console"
        ),
        pytest.param(
            _security(private_key=_NEW_PRIVATE_KEY, admin_channel_enabled=True),
            False,
            id="admin-channel",
        ),
        pytest.param(
            _security(private_key=_NEW_PRIVATE_KEY, debug_log_api_enabled=True),
            False,
            id="debug-log",
        ),
        pytest.param(
            _security(private_key=_NEW_PRIVATE_KEY, packet_signature_policy=1),
            False,
            id="signature-policy",
        ),
    ],
)
def test_firmware_keeps_rest_of_security_predicate(
    sent: config_pb2.Config.SecurityConfig, expected: bool
) -> None:
    # Differs from every "sent" below in the serial console and debug log flags, so
    # a clause that wrongly lets a case through is not hidden by "nothing else changed".
    before = _security(private_key=b"\x11" * 32, serial_enabled=True, debug_log_api_enabled=True)

    assert _firmware_keeps_rest_of_security(sent, before) is expected


def _rotation_iface(*, serial_enabled: bool) -> FakeIfaceForApply:
    iface = FakeIfaceForApply()
    security = iface.localNode.localConfig.security
    security.private_key = b"\x11" * 32
    security.serial_enabled = serial_enabled
    return iface


_SERIAL_OFF = SectionChange(
    section="security",
    kind=detect.SectionKind.CONFIG,
    changes=(FieldChange(section="security", field="serial_enabled", current=True, desired=False),),
)


def test_bare_rotation_shaped_security_write_is_sent_twice() -> None:
    iface = _rotation_iface(serial_enabled=True)
    keypair = generate_keypair()

    write_section(
        iface,  # type: ignore[arg-type]
        _SERIAL_OFF,
        key_plan=KeyPlan(regenerate=True),
        keypair=keypair,
    )

    security = iface.localNode.localConfig.security
    assert iface.localNode.written_sections == ["security", "security"]
    assert bytes(security.private_key) == keypair.private.reveal()
    assert security.serial_enabled is False


@pytest.mark.parametrize(
    ("firmware_version", "writes"),
    [
        pytest.param("2.8.0.47db0e3", 2, id="2.8.0"),
        pytest.param("2.7.26.54e0d8d", 1, id="2.7"),
        pytest.param("", 2, id="unknown"),
    ],
)
def test_only_firmware_2_8_or_unknown_gets_the_second_security_write(
    firmware_version: str, writes: int
) -> None:
    iface = _rotation_iface(serial_enabled=True)

    write_section(
        iface,  # type: ignore[arg-type]
        _SERIAL_OFF,
        key_plan=KeyPlan(regenerate=True),
        keypair=generate_keypair(),
        firmware_version=firmware_version,
    )

    assert iface.localNode.written_sections == ["security"] * writes


def test_key_rotation_with_admin_keys_is_sent_once() -> None:
    iface = _rotation_iface(serial_enabled=True)

    write_section(
        iface,  # type: ignore[arg-type]
        _SERIAL_OFF,
        key_plan=KeyPlan(
            regenerate=True, change_admin_keys=True, desired_admin_keys=(b"\x44" * 32,)
        ),
        keypair=generate_keypair(),
    )

    assert iface.localNode.written_sections == ["security"]


def test_key_only_rotation_with_nothing_else_changing_is_sent_once() -> None:
    iface = _rotation_iface(serial_enabled=False)
    change = SectionChange(section="security", kind=detect.SectionKind.CONFIG, changes=())

    write_section(
        iface,  # type: ignore[arg-type]
        change,
        key_plan=KeyPlan(regenerate=True),
        keypair=generate_keypair(),
    )

    assert iface.localNode.written_sections == ["security"]


def test_write_section_failed_write_restores_the_whole_staged_section() -> None:
    """Rollback restores the pre-call section, not an empty message."""
    iface = FakeIfaceRaisesOnWrite(OSError(errno.EIO, "simulated I/O failure"))
    lora = iface.localNode.localConfig.lora
    lora.hop_limit = 5
    lora.region = config_pb2.Config.LoRaConfig.RegionCode.EU_868
    pre_call = config_pb2.Config.LoRaConfig()
    pre_call.CopyFrom(lora)
    change = SectionChange(
        section="lora",
        kind=detect.SectionKind.CONFIG,
        changes=(FieldChange(section="lora", field="hop_limit", current=5, desired=7),),
    )

    with pytest.raises(ProvisioningError):
        write_section(iface, change)  # type: ignore[arg-type]

    assert iface.localNode.localConfig.lora == pre_call


def _lora_change(*template_values: tuple[str, object]) -> SectionChange:
    return SectionChange(
        section="lora",
        kind=detect.SectionKind.CONFIG,
        changes=(FieldChange(section="lora", field="tx_power", current=20, desired=27),),
        template_values=template_values,
    )


@pytest.mark.parametrize(
    ("field", "silent"),
    [
        pytest.param("region", 0, id="region-unset"),
        pytest.param("tx_enabled", False, id="tx-disabled"),
        pytest.param("hop_limit", 0, id="no-hops"),
    ],
)
def test_write_section_refuses_a_lora_section_that_would_go_off_the_air_unasked(
    field: str, silent: object
) -> None:
    iface = FakeIfaceForApply()
    lora = iface.localNode.localConfig.lora
    setattr(lora, field, silent)
    pre_call = config_pb2.Config.LoRaConfig()
    pre_call.CopyFrom(lora)

    with pytest.raises(PlanConflictError, match="off the air") as exc_info:
        write_section(iface, _lora_change(("tx_enabled", True), ("hop_limit", 3)))  # type: ignore[arg-type]

    assert exc_info.value.field == f"lora.{field}"
    assert iface.localNode.written_sections == []
    assert iface.localNode.localConfig.lora == pre_call


def test_the_plan_carries_every_silencing_lora_field_the_writer_checks() -> None:
    checked = {field for field, _ in device_write._SILENT_LORA_VALUES} - {"region"}

    assert checked == set(plan._SILENCING_LORA_FIELDS)


def test_write_section_refuses_an_all_default_lora_cache() -> None:
    iface = FakeIfaceForApply()
    iface.localNode.localConfig.ClearField("lora")

    with pytest.raises(PlanConflictError, match="off the air"):
        write_section(iface, _lora_change(("tx_enabled", True), ("hop_limit", 3)))  # type: ignore[arg-type]

    assert iface.localNode.written_sections == []


@pytest.mark.parametrize(
    ("field", "silent"),
    [
        pytest.param("tx_enabled", False, id="tx-disabled"),
        pytest.param("hop_limit", 0, id="no-hops"),
    ],
)
def test_write_section_sends_a_silencing_lora_value_the_template_sets(
    field: str, silent: object
) -> None:
    iface = FakeIfaceForApply()
    setattr(iface.localNode.localConfig.lora, field, silent)
    asked = {"tx_enabled": True, "hop_limit": 3, field: silent}

    write_section(iface, _lora_change(*asked.items()))  # type: ignore[arg-type]

    assert iface.localNode.written_sections == ["lora"]


def test_write_default_channel_failed_write_restores_non_default_settings() -> None:
    iface = FakeIfaceRaisesOnWrite(OSError(errno.EIO, "simulated I/O failure"))
    settings = iface.localNode.channels[0].settings.module_settings
    settings.position_precision = 10
    settings.is_muted = True
    pre_call = channel_pb2.ModuleSettings()
    pre_call.CopyFrom(settings)
    change = SectionChange(
        section="default_channel",
        kind=detect.SectionKind.CHANNEL,
        changes=(
            FieldChange(
                section="default_channel", field="position_precision", current=10, desired=12
            ),
        ),
    )

    with pytest.raises(ProvisioningError):
        write_default_channel(iface, change)  # type: ignore[arg-type]

    assert iface.localNode.channels[0].settings.module_settings == pre_call

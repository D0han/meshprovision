"""Tests for meshprovision.provisioning.readback (verify_plan; no real device)."""

from __future__ import annotations

import base64

import pytest

from meshprovision.config.template import TemplateConfig, load_template_text
from meshprovision.crypto import redact
from meshprovision.crypto.keys import encode_key, generate_keypair
from meshprovision.name_pattern import LONG_NAME_MAX_BYTES
from meshprovision.provisioning import detect
from meshprovision.provisioning import readback as readback_module
from meshprovision.provisioning.apply import WriteStatus
from meshprovision.provisioning.plan import ChangePlan, PlanInputs, build_plan
from meshprovision.provisioning.readback import verify_plan
from tests.unit.conftest import adopt_device_key_plan, make_security

pytestmark = pytest.mark.unit


def _template() -> TemplateConfig:
    return load_template_text("version: 1\n")


def test_verify_plan_all_matching_confirmed(make_live) -> None:
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)

    # Build a "live_after" identical to the plan's desired state.
    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    non_key_results = [r for r in results if r.field not in ("public_key", "admin_key")]
    assert all(r.status == WriteStatus.CONFIRMED for r in non_key_results)


def test_verify_plan_mismatch_unconfirmed_with_expected_actual(make_live) -> None:
    template = _template()
    template2 = template.model_copy(
        update={"device": template.device.model_copy(update={"role": "ROUTER"})}
    )
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live, template=template2, db_entry=None, state=detect.NodeState.FACTORY
    )
    plan = build_plan(inputs)

    live_after = make_live(
        template2,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        section_overrides={"device": {"role": "CLIENT"}},
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    role_result = next(r for r in results if r.field == "role")
    assert role_result.status == WriteStatus.UNCONFIRMED
    assert role_result.expected == "ROUTER"
    assert role_result.actual == "CLIENT"


@pytest.mark.parametrize(
    ("read_back", "status"),
    [
        pytest.param(900, WriteStatus.CONFIRMED, id="template-value"),
        pytest.param(3600, WriteStatus.CONFIRMED, id="firmware-value"),
        pytest.param(1800, WriteStatus.UNCONFIRMED, id="anything-else"),
    ],
)
def test_verify_plan_accepts_the_value_the_firmware_holds_instead(
    make_live, read_back: int, status: WriteStatus
) -> None:
    template = load_template_text("version: 1\nposition:\n  position_broadcast_secs: 900\n")
    default_primary = detect.LiveChannel(index=0, default_key=True, position_precision=12)
    live = make_live(
        template,
        firmware_version="2.7.26.54e0d8d",
        section_overrides={"position": {"position_broadcast_secs": 7200}},
        channels=(default_primary,),
    )
    plan = build_plan(PlanInputs(live=live, template=template, state=detect.NodeState.PROVISIONED))

    live_after = make_live(
        template, section_overrides={"position": {"position_broadcast_secs": read_back}}
    )
    results = verify_plan(plan, live_after, keypair=None)

    result = next(r for r in results if r.field == "position_broadcast_secs")
    assert result.status == status
    if read_back == 3600:
        assert result.message == (
            "confirmed: the firmware holds 3600 in place of 900, as the plan warned"
        )


@pytest.mark.parametrize(
    ("read_back", "status"),
    [
        pytest.param(16, WriteStatus.CONFIRMED, id="template-value"),
        pytest.param(15, WriteStatus.CONFIRMED, id="capped"),
        pytest.param(12, WriteStatus.UNCONFIRMED, id="unchanged"),
    ],
)
def test_verify_plan_accepts_the_capped_precision_of_a_public_primary(
    make_live, read_back: int, status: WriteStatus
) -> None:
    template = load_template_text("version: 1\ndefault_channel:\n  position_precision: 16\n")
    public = detect.LiveChannel(index=0, default_key=True, position_precision=12, public_key=True)
    live = make_live(
        template,
        firmware_version="2.8.2",
        default_channel_overrides={"position_precision": 12},
        channels=(public,),
    )
    plan = build_plan(PlanInputs(live=live, template=template, state=detect.NodeState.PROVISIONED))

    live_after = make_live(template, default_channel_overrides={"position_precision": read_back})
    results = verify_plan(plan, live_after, keypair=None)

    assert next(r for r in results if r.field == "position_precision").status == status


def test_verify_plan_is_unmessagable_confirmed(make_live) -> None:
    template = _template().model_copy(update={"is_unmessagable": True})
    live = make_live(template, is_unmessagable=None, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    assert plan.name_change.is_unmessagable_changed is True

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        is_unmessagable=True,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    result = next(r for r in results if r.field == "is_unmessagable")
    assert result.status == WriteStatus.CONFIRMED


def test_verify_plan_is_unmessagable_unconfirmed(make_live) -> None:
    template = _template().model_copy(update={"is_unmessagable": True})
    live = make_live(template, is_unmessagable=None, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    assert plan.name_change.is_unmessagable_changed is True

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        is_unmessagable=False,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    result = next(r for r in results if r.field == "is_unmessagable")
    assert result.status == WriteStatus.UNCONFIRMED
    assert result.expected == "True"
    assert result.actual == "False"


def _is_unmessagable_plan_and_stale_after(make_live) -> tuple[ChangePlan, detect.LiveConfig]:
    """Build a plan turning is_unmessagable on, plus a post-write state still showing it off.

    The stale state is what a ``--no-reconnect`` session re-reads: the real
    ``Node.setOwner()`` never updates the interface's cached user. The plan
    renames the node too, so all three owner fields go out in one write.
    """
    template = _template().model_copy(update={"is_unmessagable": True})
    live = make_live(template, is_unmessagable=False, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        desired_short_name="MT01",
        desired_long_name="Meshtastic MT01",
    )
    plan = build_plan(inputs)
    assert plan.name_change.is_unmessagable_changed is True
    return plan, live


def test_verify_plan_is_unmessagable_mismatch_without_read_back_is_reported_not_read_back(
    make_live,
) -> None:
    """--no-reconnect: a stale is_unmessagable is "not read back", never UNCONFIRMED.

    Before, it was the one owner field that ignored ``read_back``, so every
    --no-reconnect run changing it ended UNCERTAIN and never recorded the node.
    """
    plan, stale_after = _is_unmessagable_plan_and_stale_after(make_live)

    results = verify_plan(plan, stale_after, keypair=None, read_back=False)

    result = next(r for r in results if r.field == "is_unmessagable")
    assert (result.status, result.message) == (
        WriteStatus.CONFIRMED,
        "written; not read back (--no-reconnect)",
    )
    assert (result.expected, result.actual) == (None, None)


def test_verify_plan_without_read_back_reports_every_owner_field_alike(make_live) -> None:
    """Names and is_unmessagable go out in one setOwner() write, so they verify alike."""
    plan, stale_after = _is_unmessagable_plan_and_stale_after(make_live)
    assert plan.name_change.short_changed and plan.name_change.long_changed

    results = verify_plan(plan, stale_after, keypair=None, read_back=False)

    owner = sorted((r.field, r.status, r.message) for r in results if r.section == "owner")
    assert owner == [
        (field, WriteStatus.CONFIRMED, "written; not read back (--no-reconnect)")
        for field in ("is_unmessagable", "long_name", "short_name")
    ]


def test_apply_reuses_plan_values_equal() -> None:
    from meshprovision.provisioning import plan as plan_mod
    from meshprovision.provisioning import readback as readback_mod

    assert readback_mod.values_equal is plan_mod.values_equal


def test_verify_plan_int_one_against_desired_true_is_unconfirmed(make_live) -> None:
    template = _template()
    live = make_live(
        template,
        section_overrides={"lora": {"tx_enabled": False}},
        security=make_security(empty=True),
    )
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    tx_change = next(c for s in plan.sections for c in s.changes if c.field == "tx_enabled")
    assert tx_change.desired is True

    # The device reports the int 1 rather than the bool True.
    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        section_overrides={"lora": {"tx_enabled": 1}},
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    tx_result = next(r for r in results if r.field == "tx_enabled")
    assert tx_result.status == WriteStatus.UNCONFIRMED


def test_verify_plan_large_int_one_off_after_write_is_unconfirmed(make_live) -> None:
    """A uint32 read back one off the written value is a failed write, not a match."""
    template = _template()
    template2 = template.model_copy(
        update={"device": template.device.model_copy(update={"node_info_broadcast_secs": 10000005})}
    )
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live, template=template2, db_entry=None, state=detect.NodeState.FACTORY
    )
    plan = build_plan(inputs)

    live_after = make_live(
        template2,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        section_overrides={"device": {"node_info_broadcast_secs": 10000000}},
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    result = next(r for r in results if r.field == "node_info_broadcast_secs")
    assert result.status == WriteStatus.UNCONFIRMED
    assert (result.expected, result.actual) == ("10000005", "10000000")


def test_verify_plan_default_channel_confirmed_against_live_default_channel(make_live) -> None:
    """default_channel must be read off live_after.default_channel, not the generic value() path.

    live.value()/LiveConfig.sections/module_sections deliberately exclude
    default_channel (it is backed by a structurally different container),
    so without the dedicated branch this would always read None and
    falsely report UNCONFIRMED even on a fully successful write.
    """
    template = _template()
    template2 = template.model_copy(
        update={
            "default_channel": template.default_channel.model_copy(
                update={"position_precision": 12}
            )
        }
    )
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live, template=template2, db_entry=None, state=detect.NodeState.FACTORY
    )
    plan = build_plan(inputs)
    assert plan.section("default_channel") is not None

    live_after = make_live(
        template2,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    result = next(r for r in results if r.section == "default_channel")
    assert result.status == WriteStatus.CONFIRMED


def test_verify_plan_default_channel_mismatch_is_unconfirmed(make_live) -> None:
    template = _template()
    template2 = template.model_copy(
        update={
            "default_channel": template.default_channel.model_copy(
                update={"position_precision": 12}
            )
        }
    )
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live, template=template2, db_entry=None, state=detect.NodeState.FACTORY
    )
    plan = build_plan(inputs)

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    result = next(r for r in results if r.section == "default_channel")
    assert result.status == WriteStatus.UNCONFIRMED
    assert result.expected == "12"


def test_verify_key_material_nodedb_present_but_wrong_is_unconfirmed(make_live) -> None:
    """A present-but-mismatched NodeDB key must not satisfy the cross-check.

    _verify_key_material's dual check (LocalConfig AND NodeDB) exists
    specifically for firmware issue #7449: LocalConfig can say a key
    write succeeded while NodeDB still disagrees. LocalConfig matching
    alone must not be enough when NodeDB is available and reports a
    *different* key, not merely absent.
    """
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    assert plan.key_plan.regenerate is True
    kp = generate_keypair()
    wrong_kp = generate_keypair()

    # LocalConfig confirms the right key...
    live_after = make_live(template, security=make_security(keypair=kp))
    # ...but NodeDB reports a different one entirely.
    result = readback_module._verify_key_material(
        plan, live_after, keypair=kp, device_public_key=encode_key(wrong_kp.public)
    )

    assert result is not None
    assert result.status == WriteStatus.UNCONFIRMED


def _regenerate_plan(make_live) -> ChangePlan:
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    return build_plan(inputs)


def test_verify_key_material_names_localconfig_when_only_localconfig_differs(make_live) -> None:
    """A matching NodeDB key must not be shown as the "actual" of a LocalConfig mismatch."""
    plan = _regenerate_plan(make_live)
    kp = generate_keypair()
    wrong_kp = generate_keypair()
    live_after = make_live(_template(), security=make_security(keypair=wrong_kp))

    result = readback_module._verify_key_material(
        plan, live_after, keypair=kp, device_public_key=encode_key(kp.public)
    )

    assert result is not None
    assert result.status == WriteStatus.UNCONFIRMED
    assert result.message == "public key mismatch after write (LocalConfig)"
    assert result.expected == redact.fingerprint(kp.public)
    assert result.actual == redact.fingerprint(wrong_kp.public)


def test_verify_key_material_names_localconfig_when_its_key_is_absent(make_live) -> None:
    plan = _regenerate_plan(make_live)
    kp = generate_keypair()
    live_after = make_live(_template(), security=make_security(empty=True))

    result = readback_module._verify_key_material(
        plan, live_after, keypair=kp, device_public_key=encode_key(kp.public)
    )

    assert result is not None
    assert (result.message, result.actual) == (
        "public key mismatch after write (LocalConfig)",
        "<absent>",
    )


def test_verify_key_material_names_nodedb_when_only_nodedb_differs(make_live) -> None:
    plan = _regenerate_plan(make_live)
    kp = generate_keypair()
    wrong_kp = generate_keypair()
    live_after = make_live(_template(), security=make_security(keypair=kp))

    result = readback_module._verify_key_material(
        plan, live_after, keypair=kp, device_public_key=encode_key(wrong_kp.public)
    )

    assert result is not None
    assert result.message == "public key mismatch after write (NodeDB)"
    assert result.actual == redact.fingerprint(wrong_kp.public)


def test_verify_key_material_names_nodedb_when_its_key_does_not_decode(make_live) -> None:
    plan = _regenerate_plan(make_live)
    kp = generate_keypair()
    live_after = make_live(_template(), security=make_security(keypair=kp))

    result = readback_module._verify_key_material(
        plan, live_after, keypair=kp, device_public_key="not base64!"
    )

    assert result is not None
    assert result.message == "public key mismatch after write (NodeDB)"
    assert result.actual is not None
    assert result.actual.startswith("<NodeDB value did not decode: ")


def test_verify_plan_secret_field_expected_actual_redacted(make_live) -> None:
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        ble_pin="123456",
    )
    plan = build_plan(inputs)

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
        section_overrides={"bluetooth": {}},
    )
    results = verify_plan(plan, live_after, keypair=None)
    pin_result = next((r for r in results if r.field == "fixed_pin"), None)
    assert pin_result is not None
    assert pin_result.status == WriteStatus.UNCONFIRMED
    assert pin_result.expected == "<redacted>"
    assert pin_result.actual == "<redacted>"


def test_verify_plan_security_scalar_field_confirmed_via_live_security(make_live) -> None:
    """A security scalar field write must confirm via LiveConfig.security, not .value().

    LiveConfig.sections/module_sections deliberately exclude "security",
    so the generic live_after.value(...) lookup always returns None for
    it -- verify_plan's security branch must read via
    getattr(live_after.security, field, None) instead, or a real
    is_managed/admin_channel_enabled/etc. write would always report
    UNCONFIRMED even after a fully successful write.
    """
    template = _template()
    live = make_live(template, security=make_security(admin_channel_enabled=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    admin_channel_change = next(
        c
        for section in plan.sections
        for c in section.changes
        if section.section == "security" and c.field == "admin_channel_enabled"
    )
    assert admin_channel_change.desired is False

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(admin_channel_enabled=False),
    )
    results = verify_plan(plan, live_after, keypair=None)
    result = next(
        r for r in results if r.section == "security" and r.field == "admin_channel_enabled"
    )
    assert result.status == WriteStatus.CONFIRMED


def test_verify_plan_serial_enabled_confirmed_via_live_security(make_live) -> None:
    """serial_enabled -- like admin_channel_enabled -- must confirm via LiveConfig.security.

    template.security.serial_enabled defaults to None ("leave the
    device alone") and no other test in this suite ever sets it to a
    concrete value, so this readback path had zero coverage before this
    test despite serial_enabled being a real, documented template
    field (see the matching plan.py test for the plan-build half).
    """
    template = _template()
    opinionated_template = template.model_copy(
        update={"security": template.security.model_copy(update={"serial_enabled": True})}
    )
    live = make_live(template, security=make_security(serial_enabled=False))
    inputs = PlanInputs(
        live=live, template=opinionated_template, db_entry=None, state=detect.NodeState.FACTORY
    )
    plan = build_plan(inputs)
    serial_change = next(
        c
        for section in plan.sections
        for c in section.changes
        if section.section == "security" and c.field == "serial_enabled"
    )
    assert serial_change.desired is True

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(serial_enabled=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    result = next(r for r in results if r.section == "security" and r.field == "serial_enabled")
    assert result.status == WriteStatus.CONFIRMED


def test_verify_plan_only_long_name_changed_does_not_affect_short_name_result(
    make_live,
) -> None:
    """Verifying two independent name fields when only one of them actually changed.

    A device whose short_name already fit the pattern while long_name
    still needed rewriting. An unchanged short_name is not part of the
    plan at all (per verify_plan's short_changed/long_changed gate,
    Round 37 aspect 1 finding #2), so it must produce no result
    whatsoever -- not a trivially-CONFIRMED one -- and must not interfere
    with or get conflated with long_name's own, separately-computed
    result.
    """
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        desired_long_name="Meshtastic Node One",
    )
    plan = build_plan(inputs)
    assert not plan.name_change.short_changed
    assert plan.name_change.long_changed

    live_after = make_live(
        template,
        short_name=plan.name_change.current_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)

    assert not any(r.field == "short_name" for r in results)
    long_result = next(r for r in results if r.field == "long_name")
    assert long_result.status == WriteStatus.CONFIRMED


def test_verify_plan_unchanged_names_not_verified_against_blank_readback(
    make_live,
) -> None:
    """An empty NameChange must never be verified, even against a blank read-back.

    _verify_name's own docstring says a name that was not part of the
    plan must return None ("nothing to verify") -- but verify_plan used
    to pass concrete desired_short_name/desired_long_name unconditionally
    regardless of whether the plan actually changed them. A post-reboot
    blank getMyUser() readback (the NodeDB user entry not having
    repopulated yet -- the same condition
    test_verify_plan_empty_name_readback_is_unconfirmed_not_truncated
    guards for a name the plan DID write) for a name the plan never
    touched was misreported UNCONFIRMED, dragging the whole run into
    UNCERTAIN and blocking the database update for every field, even
    ones that verified fine. See Round 37 aspect 1 finding #2.
    """
    template = _template()
    template2 = template.model_copy(
        update={"device": template.device.model_copy(update={"role": "ROUTER"})}
    )
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live, template=template2, db_entry=None, state=detect.NodeState.FACTORY
    )
    plan = build_plan(inputs)
    assert plan.name_change.is_empty

    live_after = make_live(
        template2,
        short_name="",
        long_name="",
        section_overrides={"device": {"role": "ROUTER"}},
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)

    assert not any(r.section == "owner" for r in results)
    role_result = next(r for r in results if r.field == "role")
    assert role_result.status == WriteStatus.CONFIRMED


def test_verify_plan_only_short_name_changed_skips_blank_long_name_readback(
    make_live,
) -> None:
    """A changed name must still be verified normally when the other name is untouched.

    The mirror image of
    test_verify_plan_unchanged_names_not_verified_against_blank_readback:
    here short_name genuinely changed, so a blank readback for it is a
    real problem and must still surface as UNCONFIRMED. long_name did
    not change, so it must produce no result at all, even though its own
    readback is also blank.
    """
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        desired_short_name="AB12",
    )
    plan = build_plan(inputs)
    assert plan.name_change.short_changed
    assert not plan.name_change.long_changed

    live_after = make_live(
        template,
        short_name="",
        long_name="",
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)

    name_results = [r for r in results if r.section == "owner"]
    assert [r.field for r in name_results] == ["short_name"]
    assert name_results[0].status == WriteStatus.UNCONFIRMED


def test_verify_plan_name_mismatch_with_read_back_false_is_confirmed_not_unconfirmed(
    make_live,
) -> None:
    """--no-reconnect (``read_back=False``) downgrades a name mismatch to CONFIRMED.

    Same setup as
    test_verify_plan_only_short_name_changed_skips_blank_long_name_readback,
    which asserts UNCONFIRMED for this exact mismatch under the default
    ``read_back=True`` -- here, with ``read_back=False``, the mismatch
    must instead report CONFIRMED with a note that the write could not be
    read back, since the in-memory interface a non-reconnecting session
    re-reads may simply not reflect the same post-write state a real
    reconnect would (see _verify_name).
    """
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        desired_short_name="AB12",
    )
    plan = build_plan(inputs)
    assert plan.name_change.short_changed

    live_after = make_live(
        template,
        short_name="",
        long_name="",
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None, read_back=False)

    name_results = [r for r in results if r.section == "owner"]
    assert [r.field for r in name_results] == ["short_name"]
    assert name_results[0].status == WriteStatus.CONFIRMED
    assert name_results[0].message == "written; not read back (--no-reconnect)"


def test_verify_plan_name_truncated_confirmed(make_live) -> None:
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        desired_short_name="ABCDE",
    )
    plan = build_plan(inputs)
    live_after = make_live(
        template,
        short_name="ABCD",
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    short_result = next(r for r in results if r.field == "short_name")
    assert short_result.status == WriteStatus.CONFIRMED
    assert "truncated" in short_result.message


def _prefix_rename_plan(
    make_live, desired_long_name: str, *, old_long_name: str = "Gateway"
) -> tuple[TemplateConfig, ChangePlan]:
    """Plan a long_name change from ``old_long_name`` to ``desired_long_name``."""
    template = _template()
    live = make_live(template, long_name=old_long_name, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        desired_long_name=desired_long_name,
    )
    plan = build_plan(inputs)
    assert plan.name_change.long_changed
    return template, plan


def test_verify_plan_without_read_back_never_takes_a_stale_prefix_for_truncation(
    make_live,
) -> None:
    """--no-reconnect re-reads the PRE-write name; a prefix of the new one proves nothing.

    A stale read-back used to be taken for a firmware truncation whenever
    it was a prefix of the new name, which then wrote the old name back
    into the database. Even a new name over the 24-byte limit, with an old
    name long enough to pass for its truncation, must not be: under
    --no-reconnect the read-back is checked before truncation. Round 41's
    logic review, Finding 4.
    """
    old = "Gateway number one 12345"  # 24 bytes: a plausible truncation length
    template, plan = _prefix_rename_plan(make_live, f"{old} X", old_long_name=old)
    stale = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=old,
        security=make_security(empty=True),
    )

    results = verify_plan(plan, stale, keypair=None, read_back=False)

    long_result = next(r for r in results if r.field == "long_name")
    assert long_result.status == WriteStatus.CONFIRMED
    assert long_result.message == "written; not read back (--no-reconnect)"
    assert long_result.actual is None


def test_verify_plan_prefix_of_a_name_within_the_limit_is_unconfirmed(make_live) -> None:
    """A name that fits the limit cannot be truncated: a prefix read-back is a lost write.

    Even when the old name is long enough to pass for a truncation (23 of
    the 24 bytes here), the firmware only cuts names over its 24-byte limit.
    """
    old = "Gateway number one 1234"
    template, plan = _prefix_rename_plan(make_live, f"{old}5", old_long_name=old)
    stale = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=old,
        security=make_security(empty=True),
    )

    results = verify_plan(plan, stale, keypair=None)

    long_result = next(r for r in results if r.field == "long_name")
    assert long_result.status == WriteStatus.UNCONFIRMED
    assert long_result.actual == old


def test_verify_plan_short_stale_prefix_of_an_over_limit_name_is_unconfirmed(make_live) -> None:
    """Truncation keeps as much as fits: 7 of 24 bytes is the old name, not a truncation."""
    template, plan = _prefix_rename_plan(make_live, "Gateway with a much longer name")
    stale = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name="Gateway",
        security=make_security(empty=True),
    )

    results = verify_plan(plan, stale, keypair=None)

    long_result = next(r for r in results if r.field == "long_name")
    assert long_result.status == WriteStatus.UNCONFIRMED
    assert "truncated" not in long_result.message


def test_verify_plan_empty_name_readback_is_unconfirmed_not_truncated(make_live) -> None:
    """An empty read-back is not truncation -- it's an unavailable NodeDB read.

    getMyUser() (the source of both short_name/long_name) can legitimately
    return None right after a reboot, before the NodeDB entry repopulates --
    the same condition _verify_key_material already treats as unavailable
    for the sibling getPublicKey() read. Before this guard,
    "".startswith("") was trivially satisfied and this was misreported
    CONFIRMED, silently persisting a blank name over a good one. See
    Round 35's plan-apply review.
    """
    template = _template()
    live = make_live(template, short_name="OLD1", security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        desired_short_name="MT00",
    )
    plan = build_plan(inputs)
    assert plan.name_change.short_changed
    live_after = make_live(
        template,
        short_name="",
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    short_result = next(r for r in results if r.field == "short_name")
    assert short_result.status == WriteStatus.UNCONFIRMED
    assert "truncated" not in short_result.message


@pytest.mark.parametrize(
    ("desired", "actual"),
    [("ABCDE", "WXYZ"), ("ABCD", "ABC")],
    ids=["over-limit-but-not-a-prefix", "prefix-but-desired-fits-the-limit"],
)
def test_is_firmware_truncation_rejects_a_non_truncation(desired: str, actual: str) -> None:
    assert readback_module._is_firmware_truncation(desired, actual, field="short_name") is False


def test_is_firmware_truncation_accepts_a_cut_that_falls_three_bytes_short() -> None:
    """A 4-byte character straddling the limit leaves the read-back 3 bytes short of it."""
    kept = "x" * (LONG_NAME_MAX_BYTES - 3)

    is_truncation = readback_module._is_firmware_truncation(
        kept + "\U0001f600tail", kept, field="long_name"
    )

    assert is_truncation is True


def test_is_firmware_truncation_rejects_a_read_back_four_bytes_short() -> None:
    """No UTF-8 character is wider than 4 bytes, so a real cut is never more than 3 short."""
    kept = "x" * (LONG_NAME_MAX_BYTES - 4)

    is_truncation = readback_module._is_firmware_truncation(
        kept + "yyyyyy", kept, field="long_name"
    )

    assert is_truncation is False


def test_is_firmware_truncation_accepts_a_legacy_25_byte_name_cut_to_24() -> None:
    """A name stored under the old 25-byte limit reads back cut to firmware 2.8's 24."""
    assert LONG_NAME_MAX_BYTES == 24

    assert readback_module._is_firmware_truncation("X" * 25, "X" * 24, field="long_name") is True


@pytest.mark.parametrize(
    ("desired", "actual"),
    [
        ("x" * 23 + "\u00e9tail", "x" * 23 + "?"),
        ("x" * 22 + "\u20actail", "x" * 22 + "??"),
        ("x" * 21 + "\U0001f600tail", "x" * 21 + "???"),
    ],
    ids=["2-byte-char", "3-byte-char", "4-byte-char"],
)
def test_is_firmware_truncation_accepts_the_2_8_3_question_mark_cut(
    desired: str, actual: str
) -> None:
    """2.8.0-2.8.3 cut at byte 24 and turn each byte of the split character into '?'."""
    assert readback_module._is_firmware_truncation(desired, actual, field="long_name") is True


def test_is_firmware_truncation_accepts_the_develop_boundary_cut() -> None:
    """Firmware develop (67d5b2c9e) drops the split character instead."""
    is_truncation = readback_module._is_firmware_truncation(
        "x" * 22 + "\u20actail", "x" * 22, field="long_name"
    )

    assert is_truncation is True


@pytest.mark.parametrize(
    ("desired", "actual"),
    [
        ("x" * 23 + "\u00e9", "x" * 22 + "?"),
        ("x" * 22 + "\u20actail", "x" * 22 + "?"),
        ("x" * 22 + "\u20actail", "x" * 21 + "y??"),
    ],
    ids=["desired-fits-the-limit", "too-few-question-marks", "not-the-desired-prefix"],
)
def test_is_firmware_truncation_rejects_other_question_mark_read_backs(
    desired: str, actual: str
) -> None:
    assert readback_module._is_firmware_truncation(desired, actual, field="long_name") is False


def test_verify_plan_confirms_the_question_mark_cut_and_reports_it(make_live) -> None:
    desired = "Gateway number one 123\u20ac!"  # 26 bytes; the euro sign spans bytes 23-25
    template, plan = _prefix_rename_plan(make_live, desired)
    cut = "Gateway number one 123??"
    after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=cut,
        security=make_security(empty=True),
    )

    results = verify_plan(plan, after, keypair=None)

    long_result = next(r for r in results if r.field == "long_name")
    assert long_result.status == WriteStatus.CONFIRMED
    assert long_result.actual == cut


def test_verify_plan_key_confirmed_needs_both_agree(make_live) -> None:
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    kp = generate_keypair()

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(keypair=kp),
    )
    results = verify_plan(plan, live_after, keypair=kp, device_public_key=kp.public_b64)
    key_result = next(r for r in results if r.field == "public_key")
    assert key_result.status == WriteStatus.CONFIRMED


def test_verify_plan_key_rejects_noncanonically_encoded_nodedb_key(make_live) -> None:
    """Reject a non-canonically-encoded NodeDB key rather than confirm it.

    A NodeDB public key that decodes to the right bytes via non-canonical
    base64 (stray padding bits) must not be silently confirmed -- it should
    go through the same strict decode (:func:`crypto.keys.decode_key`) used
    everywhere else key material is decoded, not a hand-rolled, more lenient
    ``base64.b64decode``.
    """
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    kp = generate_keypair()

    canonical = base64.b64encode(kp.public).decode("ascii")
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    noncanonical = next(
        candidate
        for c in alphabet
        if (candidate := canonical[:-2] + c + canonical[-1]) != canonical
        and base64.b64decode(candidate, validate=True) == kp.public
    )

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(keypair=kp),
    )
    results = verify_plan(plan, live_after, keypair=kp, device_public_key=noncanonical)
    key_result = next(r for r in results if r.field == "public_key")
    assert key_result.status == WriteStatus.UNCONFIRMED
    # The NodeDB value never became comparable at all -- distinct from a
    # decoded-but-differs mismatch, whose `actual` is a key fingerprint.
    assert key_result.actual is not None
    assert "did not decode" in key_result.actual
    assert "non-canonical base64 encoding" in key_result.actual


def test_verify_plan_key_mismatch_unconfirmed_with_fingerprints(make_live) -> None:
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    kp = generate_keypair()
    other_kp = generate_keypair()

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(keypair=other_kp),
    )
    results = verify_plan(plan, live_after, keypair=kp, device_public_key=other_kp.public_b64)
    key_result = next(r for r in results if r.field == "public_key")
    assert key_result.status == WriteStatus.UNCONFIRMED
    assert key_result.expected is not None and key_result.expected.startswith("sha256:")
    assert key_result.actual is not None and key_result.actual.startswith("sha256:")


def test_verify_plan_key_none_device_public_key_confirmed_with_note(make_live) -> None:
    template = _template()
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(live=live, template=template, db_entry=None, state=detect.NodeState.FACTORY)
    plan = build_plan(inputs)
    kp = generate_keypair()

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(keypair=kp),
    )
    results = verify_plan(plan, live_after, keypair=kp, device_public_key=None)
    key_result = next(r for r in results if r.field == "public_key")
    assert key_result.status == WriteStatus.CONFIRMED
    assert "NodeDB cross-check unavailable" in key_result.message


def test_verify_plan_adopt_device_key_confirmed_when_still_present(
    make_live, keypair_factory
) -> None:
    kp = keypair_factory()
    other_kp = keypair_factory()
    plan = adopt_device_key_plan(make_live, kp, other_kp)

    live_after = make_live(_template(), security=make_security(keypair=kp))
    results = verify_plan(plan, live_after, keypair=kp, device_public_key=kp.public_b64)
    key_result = next(r for r in results if r.field == "public_key")
    assert key_result.status == WriteStatus.CONFIRMED


def test_verify_plan_adopt_device_key_unconfirmed_when_key_reverts_across_reboot(
    make_live, keypair_factory
) -> None:
    """Regression test for firmware issue #7449.

    The adopted key must be re-verified after this run's writes, not
    assumed to still be present. An earlier section's write in the same
    plan can trigger a reboot that silently reverts a key that was never
    even written this run.
    """
    kp = keypair_factory()
    other_kp = keypair_factory()
    reverted_kp = keypair_factory()
    plan = adopt_device_key_plan(make_live, kp, other_kp)

    # Simulates the device's key reverting across a reboot triggered by some
    # other section write earlier in the same plan -- kp was on the device
    # when detected, but is no longer there by the time this run verifies.
    live_after = make_live(_template(), security=make_security(keypair=reverted_kp))
    results = verify_plan(plan, live_after, keypair=kp, device_public_key=reverted_kp.public_b64)
    key_result = next(r for r in results if r.field == "public_key")
    assert key_result.status == WriteStatus.UNCONFIRMED


def test_verify_plan_admin_keys_compared_sorted(make_live, make_admin_key) -> None:
    admin1 = make_admin_key("ADMIN1")
    template = _template().model_copy(update={"admin_nodes": ("ADMIN1",)})
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        admin_keys=(admin1,),
    )
    plan = build_plan(inputs)

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(admin_keys=(admin1.public,)),
    )
    results = verify_plan(plan, live_after, keypair=None)
    admin_result = next(r for r in results if r.field == "admin_key")
    assert admin_result.status == WriteStatus.CONFIRMED


def test_verify_plan_admin_keys_mismatch_is_unconfirmed(make_live, make_admin_key) -> None:
    """The admin-key write-verify mismatch branch, never exercised by any existing test.

    Every other admin-key verify test (including the CONFIRMED case just
    above) reports the device holding exactly the desired keys -- this is
    a security-relevant write-verify check, so its failure path deserves
    direct coverage, not just the happy path.
    """
    admin1 = make_admin_key("ADMIN1")
    template = _template().model_copy(update={"admin_nodes": ("ADMIN1",)})
    live = make_live(template, security=make_security(empty=True))
    inputs = PlanInputs(
        live=live,
        template=template,
        db_entry=None,
        state=detect.NodeState.FACTORY,
        admin_keys=(admin1,),
    )
    plan = build_plan(inputs)

    # The device's post-write admin_key list is empty, not the desired ADMIN1 key.
    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
    )
    results = verify_plan(plan, live_after, keypair=None)
    admin_result = next(r for r in results if r.field == "admin_key")
    assert admin_result.status == WriteStatus.UNCONFIRMED
    assert admin_result.expected is not None and admin_result.expected.startswith("sha256:")
    assert admin_result.actual == "<none>"


def test_verify_plan_admin_keys_with_an_extra_key_left_on_the_device_is_unconfirmed(
    make_live, make_admin_key
) -> None:
    """Round 76 T3: the desired keys plus a revoked one still on the device is no match."""
    admin1 = make_admin_key("ADMIN1")
    revoked = generate_keypair().public
    template = _template().model_copy(update={"admin_nodes": ("ADMIN1",)})
    live = make_live(template, security=make_security(empty=True))
    plan = build_plan(
        PlanInputs(
            live=live,
            template=template,
            db_entry=None,
            state=detect.NodeState.FACTORY,
            admin_keys=(admin1,),
        )
    )

    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(admin_keys=(admin1.public, revoked)),
    )
    results = verify_plan(plan, live_after, keypair=None)

    admin_result = next(r for r in results if r.field == "admin_key")
    assert admin_result.status == WriteStatus.UNCONFIRMED
    assert admin_result.actual is not None
    assert redact.fingerprint(revoked) in admin_result.actual


def _role_change_plan_and_stale_after(
    make_live, *, security: detect.LiveSecurity
) -> tuple[ChangePlan, detect.LiveConfig]:
    """Plan a CLIENT -> ROUTER role change, and a read-back still showing CLIENT."""
    template = _template()
    router = template.model_copy(
        update={"device": template.device.model_copy(update={"role": "ROUTER"})}
    )
    live = make_live(template, security=make_security(empty=True))
    plan = build_plan(
        PlanInputs(live=live, template=router, db_entry=None, state=detect.NodeState.FACTORY)
    )
    live_after = make_live(
        router,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        section_overrides={"device": {"role": "CLIENT"}},
        security=security,
    )
    return plan, live_after


def test_verify_plan_skips_a_section_that_was_never_attempted(make_live) -> None:
    plan, live_after = _role_change_plan_and_stale_after(
        make_live, security=make_security(empty=True)
    )

    results = verify_plan(plan, live_after, keypair=None, attempted_sections=frozenset())

    assert [r for r in results if r.section == "device"] == []


def test_verify_plan_leaves_admin_keys_alone_when_the_plan_does_not_change_them(
    make_live, make_admin_key
) -> None:
    """A device already holding admin keys is not "mismatched" by a plan that never touched them."""
    held = make_admin_key("ADMIN1")
    plan, live_after = _role_change_plan_and_stale_after(
        make_live, security=make_security(admin_keys=(held.public,))
    )
    assert not plan.key_plan.change_admin_keys

    results = verify_plan(plan, live_after, keypair=None)

    assert [r for r in results if r.field == "admin_key"] == []


def test_verify_plan_skips_admin_keys_when_security_was_never_attempted(
    make_live, make_admin_key
) -> None:
    admin1 = make_admin_key("ADMIN1")
    template = _template().model_copy(update={"admin_nodes": ("ADMIN1",)})
    live = make_live(template, security=make_security(empty=True))
    plan = build_plan(
        PlanInputs(
            live=live,
            template=template,
            db_entry=None,
            state=detect.NodeState.FACTORY,
            admin_keys=(admin1,),
        )
    )
    assert plan.key_plan.change_admin_keys
    live_after = make_live(
        template,
        short_name=plan.name_change.desired_short_name,
        long_name=plan.name_change.desired_long_name,
        security=make_security(empty=True),
    )

    results = verify_plan(plan, live_after, keypair=None, attempted_sections=frozenset({"device"}))

    assert [r for r in results if r.field == "admin_key"] == []

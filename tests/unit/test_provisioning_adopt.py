"""Tests for meshprovision.provisioning.adopt."""

from __future__ import annotations

import base64
import dataclasses
from datetime import UTC, datetime

import pytest

from meshprovision.crypto.keys import KeyPair, encode_key
from meshprovision.db.keys import KeyRecord, KeyRepository
from meshprovision.db.nodes import NodeRecord, NodeRepository
from meshprovision.db.schema import KeyOrigin, KeyType, ManagementMode
from meshprovision.errors import AdoptionRefusedError, KeyMaterialError
from meshprovision.provisioning import adopt as adopt_mod
from meshprovision.provisioning.adopt import (
    adopted_record,
    build_adoption_report,
    capture_ble_pin,
    check_name_pattern_fit,
    classify_live_admin_keys,
    persist_adoption,
)
from meshprovision.provisioning.detect import LiveSecurity
from tests.conftest import BASE64_KEY_RE
from tests.unit.conftest import make_security

pytestmark = pytest.mark.unit


# ---------------------------------------------------------------------------
# classify_live_admin_keys
# ---------------------------------------------------------------------------


def test_classify_live_admin_keys_unregistered(make_live, template, keypair_factory) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))

    result = classify_live_admin_keys(live, {})

    assert len(result) == 1
    assert result[0].material == key
    assert result[0].refs == ()
    assert result[0].preferred_ref is None


def test_classify_live_admin_keys_single_match(make_live, template, keypair_factory) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))

    result = classify_live_admin_keys(live, {"ADMIN1_pub": key})

    assert result[0].refs == ("ADMIN1_pub",)
    assert result[0].preferred_ref == "ADMIN1_pub"


def test_classify_live_admin_keys_prefers_human_label_over_node_id_ref(
    make_live, template, keypair_factory
) -> None:
    key = keypair_factory().public
    public_keys = {"deadbe01_pub": key, "ADMIN1_pub": key}
    live = make_live(template, security=make_security(admin_keys=(key,)))

    first = classify_live_admin_keys(live, public_keys)
    second = classify_live_admin_keys(live, public_keys)

    assert first == second
    assert first[0].refs == ("ADMIN1_pub", "deadbe01_pub")
    assert first[0].preferred_ref == "ADMIN1_pub"


def test_live_admin_key_repr_never_exposes_material(make_live, template, keypair_factory) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))

    result = classify_live_admin_keys(live, {})

    rendered = repr(result[0])
    assert result[0].fingerprint in rendered
    assert base64.b64encode(key).decode("ascii") not in rendered


def test_classify_live_admin_keys_preserves_device_order(
    make_live, template, keypair_factory
) -> None:
    key_a = keypair_factory().public
    key_b = keypair_factory().public
    public_keys = {"A_pub": key_a}
    live = make_live(template, security=make_security(admin_keys=(key_b, key_a)))

    result = classify_live_admin_keys(live, public_keys)

    assert result[0].material == key_b
    assert result[0].refs == ()
    assert result[1].material == key_a
    assert result[1].refs == ("A_pub",)


# ---------------------------------------------------------------------------
# check_name_pattern_fit
# ---------------------------------------------------------------------------


def test_check_name_pattern_fit_both_fit(template) -> None:
    findings = check_name_pattern_fit(template, short_name="MT00", long_name="Meshtastic MT00")

    assert findings == ()


def test_check_name_pattern_fit_neither_fits(template) -> None:
    findings = check_name_pattern_fit(template, short_name="ABCD", long_name="Custom Name")

    assert len(findings) == 2
    assert "short_name" in findings[0]
    assert "long_name" in findings[1]


def test_check_name_pattern_fit_mixed(template) -> None:
    findings = check_name_pattern_fit(template, short_name="MT00", long_name="Custom Name")

    assert len(findings) == 1
    assert "long_name" in findings[0]


@pytest.mark.parametrize(("short", "long"), [("", ""), ("", "Custom Name"), ("ABCD", "")])
def test_check_name_pattern_fit_does_not_warn_about_an_empty_name(
    template, short: str, long: str
) -> None:
    """An empty name is no evidence: a re-adopt keeps the recorded one."""
    findings = check_name_pattern_fit(template, short_name=short, long_name=long)

    assert len(findings) == int(bool(short)) + int(bool(long))
    assert not any("''" in finding for finding in findings)


def test_check_name_pattern_fit_shows_the_stripped_recorded_value(template) -> None:
    findings = check_name_pattern_fit(template, short_name="AB ", long_name=" Gateway Hill")

    assert "short_name 'AB ' does not match" in findings[0]
    assert findings[0].endswith("-- recorded as 'AB'.")
    assert findings[1].endswith("-- recorded as 'Gateway Hill'.")


def test_check_name_pattern_fit_unpadded_name_is_recorded_as_is(template) -> None:
    (finding,) = check_name_pattern_fit(template, short_name="MT00", long_name="Custom Name")

    assert finding.endswith("-- recorded as-is.")


# ---------------------------------------------------------------------------
# capture_ble_pin
# ---------------------------------------------------------------------------


def test_capture_ble_pin_fixed_pin_zero_pads(make_live, template) -> None:
    live = make_live(
        template, section_overrides={"bluetooth": {"mode": "FIXED_PIN", "fixed_pin": 42}}
    )

    assert capture_ble_pin(live) == "000042"


def test_capture_ble_pin_random_pin_not_captured(make_live, template) -> None:
    live = make_live(
        template, section_overrides={"bluetooth": {"mode": "RANDOM_PIN", "fixed_pin": 42}}
    )

    assert capture_ble_pin(live) is None


def test_capture_ble_pin_missing_mode_not_captured(make_live, template) -> None:
    live = make_live(template)

    assert capture_ble_pin(live) is None


def test_capture_ble_pin_malformed_value_does_not_raise(make_live, template) -> None:
    live = make_live(
        template,
        section_overrides={"bluetooth": {"mode": "FIXED_PIN", "fixed_pin": "not-a-number"}},
    )

    assert capture_ble_pin(live) is None


def test_capture_ble_pin_out_of_range_not_captured(make_live, template) -> None:
    live = make_live(
        template, section_overrides={"bluetooth": {"mode": "FIXED_PIN", "fixed_pin": 0}}
    )

    assert capture_ble_pin(live) is None


# ---------------------------------------------------------------------------
# build_adoption_report
# ---------------------------------------------------------------------------


def test_build_adoption_report_region_role_map_cleanly(make_live, template) -> None:
    live = make_live(template)

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.region == "EU_868"
    assert report.role == "CLIENT"
    assert report.warnings == ()


def test_build_adoption_report_region_role_unmappable_no_fallback(make_live, template) -> None:
    live = make_live(
        template,
        section_overrides={"lora": {"region": "MARS"}, "device": {"role": "SUPERVISOR"}},
    )

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.region == ""
    assert report.role == ""
    assert any("MARS" in w for w in report.warnings)
    assert any("SUPERVISOR" in w for w in report.warnings)


def test_build_adoption_report_region_role_absent(make_live, template) -> None:
    live = make_live(template, section_overrides={"lora": {"region": ""}, "device": {"role": ""}})

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.region == ""
    assert report.role == ""
    assert report.warnings == ()


def test_build_adoption_report_hw_model_unrecognized_warns(make_live, template) -> None:
    """An unrecognized live hw_model warns, mirroring the region/role convention.

    Regression test: hw_model resolution used to collapse "device
    reported nothing" and "device reported an hw_model our enum table
    doesn't recognize" into the same silent ``hw_model == ""``, with no
    warning either way -- unlike region/role, which explicitly warn on
    an unmappable value. Here ``hw_model_raw`` simulates the "reported
    but unrecognized" case specifically.
    """
    live = make_live(template, hw_model="", hw_model_raw="FUTURE_BOARD_9000")

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.hw_model == ""
    assert any("FUTURE_BOARD_9000" in w for w in report.warnings)


def test_build_adoption_report_hw_model_not_reported_is_silent(make_live, template) -> None:
    """A device that simply never reported an hw_model must not warn.

    Distinct from the unrecognized case above: ``hw_model_raw is None``
    means nothing was reported at all -- genuinely nothing to warn
    about, same as region/role's own "absent" case.
    """
    live = make_live(template, hw_model="", hw_model_raw=None)

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.hw_model == ""
    assert report.warnings == ()


def test_build_adoption_report_role_raw_unrecognized_warns_and_stays_empty(
    make_live, template
) -> None:
    """Regression test for Round 35's backup-adoption review, Finding 2.

    role_raw is only ever set by a --from-backup node-db export whose
    role string this build's role_table doesn't recognize (the protobuf
    field itself was left at its default, since there is no numeric
    value to assign it) -- build_adoption_report must warn and record an
    empty role, mirroring hw_model_raw's convention, rather than trust
    whatever live.value("device", "role") happens to read back.
    """
    live = make_live(template, section_overrides={"device": {"role": "CLIENT"}})
    live = dataclasses.replace(live, role_raw="FUTURE_ROLE_9")

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.role == ""
    assert any("FUTURE_ROLE_9" in w for w in report.warnings)


def test_build_adoption_report_firmware_vulnerable(make_live, template) -> None:
    live = make_live(template, firmware_version="2.6.0")

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.firmware_vulnerable is True


def test_build_adoption_report_firmware_not_vulnerable(make_live, template) -> None:
    live = make_live(template, firmware_version="2.7.11")

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.firmware_vulnerable is False


def test_build_adoption_report_unparseable_firmware_warns_not_silently_safe(
    make_live, template
) -> None:
    live = make_live(template, firmware_version="not-a-version")

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.firmware_vulnerable is None
    assert any(
        "could not be parsed" in w and "CVE-2025-52464" in w and "unknown" in w
        for w in report.warnings
    )


def test_build_adoption_report_missing_firmware_warns_not_silently_safe(
    make_live, template
) -> None:
    live = make_live(template, firmware_version="")

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.firmware_vulnerable is None
    assert any(
        "no firmware version reported" in w and "CVE-2025-52464" in w and "unknown" in w
        for w in report.warnings
    )


def test_build_adoption_report_is_managed_reflected(make_live, template) -> None:
    live = make_live(template, security=make_security(is_managed=True))

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.is_managed is True


def test_build_adoption_report_warns_on_weak_live_admin_key(make_live, template) -> None:
    """Regression test: mesh adopt must actually audit live admin keys.

    known_bad was previously loaded by the caller and threaded all the
    way into build_adoption_report, then explicitly discarded
    (`del known_bad`) -- an inventory command that reports firmware
    vulnerability but says nothing about a structurally broken admin key
    is an incomplete "should I trust this device" picture.
    """
    live = make_live(template, security=make_security(admin_keys=(bytes(32),)))

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert any("admin key" in w and "weak-key audit" in w for w in report.warnings)


def test_build_adoption_report_healthy_live_admin_key_no_warning(
    make_live, template, keypair_factory
) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert not any("weak-key audit" in w for w in report.warnings)


def test_build_adoption_report_warns_on_blocklisted_live_admin_key(
    make_live, template, keypair_factory
) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset({key})
    )

    assert any("admin key" in w and "weak-key audit" in w for w in report.warnings)


# ---------------------------------------------------------------------------
# adopted_record
# ---------------------------------------------------------------------------


def test_adopted_record_fresh_adopt(make_live, template, keypair_factory) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))
    report = build_adoption_report(
        live,
        existing=None,
        public_keys={"ADMIN1_pub": key},
        template=template,
        known_bad=frozenset(),
    )
    now = datetime(2026, 1, 1, tzinfo=UTC)

    record = adopted_record(report, now=now)

    assert record.management is ManagementMode.OBSERVED
    assert record.authorized_admin_keys == ("ADMIN1_pub",)
    assert record.first_added_ts == now
    assert record.last_updated_ts == now


def test_adopted_record_deduplicates_a_key_reported_twice_by_the_device(
    make_live, template, keypair_factory
) -> None:
    """Regression test: a duplicate live report must not persist a duplicate ref.

    classify_live_admin_keys() deliberately never dedupes (a device
    reporting the same key twice yields two LiveAdminKey entries), but
    the persisted authorized_admin_keys cell must not assert the same
    ref twice.
    """
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key, key)))
    report = build_adoption_report(
        live,
        existing=None,
        public_keys={"ADMIN1_pub": key},
        template=template,
        known_bad=frozenset(),
    )
    assert len(report.admin_keys) == 2

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.authorized_admin_keys == ("ADMIN1_pub",)


def test_adopted_record_persists_unregistered_admin_keys_only(
    make_live, template, keypair_factory
) -> None:
    """A registered key never contributes to unregistered_admin_keys."""
    registered_key = keypair_factory().public
    unregistered_key = keypair_factory().public
    live = make_live(
        template, security=make_security(admin_keys=(registered_key, unregistered_key))
    )
    report = build_adoption_report(
        live,
        existing=None,
        public_keys={"ADMIN1_pub": registered_key},
        template=template,
        known_bad=frozenset(),
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.authorized_admin_keys == ("ADMIN1_pub",)
    assert record.unregistered_admin_key_materials() == (unregistered_key,)


def test_adopted_record_uses_observed_refs_for_an_unregistered_key(
    make_live, template, keypair_factory
) -> None:
    """A caller-supplied observed_refs entry resolves the key, draining the column."""
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(
        report, now=datetime(2026, 1, 1, tzinfo=UTC), observed_refs={key: "observed-ab12cd34_pub"}
    )

    assert record.authorized_admin_keys == ("observed-ab12cd34_pub",)
    assert record.unregistered_admin_key_materials() == ()


def test_adopted_record_omitting_observed_refs_preserves_old_behavior(
    make_live, template, keypair_factory
) -> None:
    """The default empty observed_refs reproduces the pre-registration behavior."""
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.authorized_admin_keys == ()
    assert record.unregistered_admin_key_materials() == (key,)


def test_adopted_record_malformed_key_ignores_observed_refs(
    make_live, template, keypair_factory
) -> None:
    """observed_refs has no entry for malformed material; it still lands nowhere."""
    good_key = keypair_factory().public
    malformed = b"\x01\x02\x03"
    live = make_live(template, security=make_security(admin_keys=(good_key, malformed)))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(
        report,
        now=datetime(2026, 1, 1, tzinfo=UTC),
        observed_refs={good_key: "observed-ab12cd34_pub"},
    )

    assert record.authorized_admin_keys == ("observed-ab12cd34_pub",)
    assert record.unregistered_admin_key_materials() == ()


def test_adopted_record_deduplicates_unregistered_key_reported_twice(
    make_live, template, keypair_factory
) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key, key)))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    assert len(report.admin_keys) == 2

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.unregistered_admin_key_materials() == (key,)


def test_adopted_record_skips_a_malformed_length_unregistered_key(
    make_live, template, keypair_factory
) -> None:
    """A malformed-length admin key degrades (is skipped), never crashes persistence.

    detect.py applies no length check on security.admin_key, so a
    non-32-byte value is reachable in practice; the report's own
    warnings already flag it separately (build_adoption_report's
    weak-key-audit loop).
    """
    good_key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(good_key, b"\x01\x02\x03")))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    assert len(report.admin_keys) == 2

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.unregistered_admin_key_materials() == (good_key,)


def test_adopted_record_keeps_a_well_formed_key_reported_after_a_malformed_one(
    make_live, template, keypair_factory
) -> None:
    """The malformed-key skip must continue the loop, never abandon it.

    With the malformed key reported FIRST, a `break` regression in
    adopted_record's unregistered-key loop would silently drop every
    well-formed key the device reports after it. The warning assertion
    pins the coupling that makes the silent skip acceptable at all:
    build_adoption_report audits (and warns about) the very same key
    adopted_record then drops, so the operator is never left with a key
    that vanished without a word.
    """
    good_key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(b"\x01\x02\x03", good_key)))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    assert len(report.admin_keys) == 2

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.unregistered_admin_key_materials() == (good_key,)
    assert any("malformed key material" in w for w in report.warnings)


def test_adopted_record_reuse_replaces_stale_unregistered_keys(
    make_live, template, keypair_factory
) -> None:
    """Full-replace, matching authorized_admin_keys: drops a key no longer live."""
    live_key = keypair_factory().public
    stale_key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(live_key,)))
    existing = NodeRecord(node_id="deadbe01", unregistered_admin_keys=(encode_key(stale_key),))
    report = build_adoption_report(
        live, existing=existing, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.unregistered_admin_key_materials() == (live_key,)
    assert stale_key not in record.unregistered_admin_key_materials()


def _re_adopt_record() -> NodeRecord:
    return NodeRecord(
        node_id="deadbe01",
        short_name="MT00",
        long_name="Meshtastic MT00",
        hw_model="TBEAM",
        firmware_version="2.6.0",
        role="ROUTER",
        region="US",
        ble_pin="123456",
    )


def test_re_adopt_with_no_information_keeps_every_recorded_value(make_live, template) -> None:
    """A backup-only re-adopt reports these as empty: that is no evidence, so nothing is blanked."""
    live = make_live(template, hw_model="", firmware_version="")
    report = build_adoption_report(
        live, existing=_re_adopt_record(), public_keys={}, template=template, known_bad=frozenset()
    )
    report = dataclasses.replace(report, role="", region="")
    assert report.ble_pin is None

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert (record.hw_model, record.firmware_version, record.role, record.region) == (
        "TBEAM",
        "2.6.0",
        "ROUTER",
        "US",
    )
    assert record.ble_pin is not None
    assert record.ble_pin.get_secret_value() == "123456"


@pytest.mark.parametrize(
    ("short_name", "long_name", "expected"),
    [
        ("", "", ("MT00", "Meshtastic MT00")),
        ("", "Renamed", ("MT00", "Renamed")),
        ("NEW1", "", ("NEW1", "Meshtastic MT00")),
    ],
    ids=["both-blank", "short-blank", "long-blank"],
)
def test_re_adopt_with_a_blank_name_keeps_the_recorded_name(
    make_live, template, short_name: str, long_name: str, expected: tuple[str, str]
) -> None:
    """A NodeDB not yet repopulated after a reboot, or an owner-less backup, reports ""."""
    report = build_adoption_report(
        make_live(template),
        existing=_re_adopt_record(),
        public_keys={},
        template=template,
        known_bad=frozenset(),
    )
    report = dataclasses.replace(report, short_name=short_name, long_name=long_name)

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert (record.short_name, record.long_name) == expected


def test_first_adopt_with_blank_names_records_them_blank(make_live, template) -> None:
    report = build_adoption_report(
        make_live(template), existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    report = dataclasses.replace(report, short_name="", long_name="")

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert (record.short_name, record.long_name) == ("", "")


def _pin_lines(report: adopt_mod.AdoptionReport) -> list[str]:
    return [line for line in report.describe() if "BLE PIN" in line]


def test_describe_says_a_recorded_pin_is_kept_when_the_device_has_none(make_live, template) -> None:
    report = build_adoption_report(
        make_live(template),
        existing=_re_adopt_record(),
        public_keys={},
        template=template,
        known_bad=frozenset(),
    )
    assert report.ble_pin is None

    lines = report.describe()

    assert _pin_lines(report) == [
        "no fixed BLE PIN on the device; the PIN already recorded will be kept "
        "and set on enrollment"
    ]
    assert not any("123456" in line for line in lines)


@pytest.mark.parametrize(
    ("bluetooth", "existing", "expected"),
    [
        (
            {"mode": "FIXED_PIN", "fixed_pin": 654321},
            _re_adopt_record(),
            "a fixed BLE PIN was captured and will be preserved on enrollment",
        ),
        (None, None, "no fixed BLE PIN captured; enrolling this node will set a new one"),
        (
            None,
            _re_adopt_record().with_updates(ble_pin=None),
            "no fixed BLE PIN captured; enrolling this node will set a new one",
        ),
    ],
    ids=["captured", "first-adopt", "re-adopt-without-recorded-pin"],
)
def test_describe_pin_line(
    make_live,
    template,
    bluetooth: dict[str, object] | None,
    existing: NodeRecord | None,
    expected: str,
) -> None:
    overrides = {"bluetooth": bluetooth} if bluetooth is not None else {}
    report = build_adoption_report(
        make_live(template, section_overrides=overrides),
        existing=existing,
        public_keys={},
        template=template,
        known_bad=frozenset(),
    )

    assert _pin_lines(report) == [expected]
    assert not any(pin in line for line in report.describe() for pin in ("123456", "654321"))


def test_re_adopt_with_new_live_values_updates_them(make_live, template) -> None:
    live = make_live(template, hw_model="RAK4631", firmware_version="2.7.11")
    report = build_adoption_report(
        live, existing=_re_adopt_record(), public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert (record.hw_model, record.firmware_version, record.role, record.region) == (
        "RAK4631",
        "2.7.11",
        "CLIENT",
        "EU_868",
    )


def test_adopted_record_reuse_drops_stale_ref_and_preserves_history(
    make_live, template, keypair_factory
) -> None:
    live_key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(live_key,)))
    existing = NodeRecord(
        node_id="deadbe01",
        authorized_admin_keys=("ADMIN1_pub", "STALE_pub"),
        notes="do not lose me",
        first_added_ts=datetime(2020, 1, 1, tzinfo=UTC),
    )
    report = build_adoption_report(
        live,
        existing=existing,
        public_keys={"ADMIN1_pub": live_key},
        template=template,
        known_bad=frozenset(),
    )
    now = datetime(2026, 1, 1, tzinfo=UTC)

    record = adopted_record(report, now=now)

    assert record.authorized_admin_keys == ("ADMIN1_pub",)
    assert "STALE_pub" not in record.authorized_admin_keys
    assert record.notes == "do not lose me"
    assert record.first_added_ts == datetime(2020, 1, 1, tzinfo=UTC)
    assert record.last_updated_ts == now


def test_adopted_record_leaves_role_region_untouched_when_unmapped(
    make_live, template, keypair_factory
) -> None:
    live = make_live(
        template, section_overrides={"lora": {"region": "MARS"}, "device": {"role": "SUPERVISOR"}}
    )
    existing = NodeRecord(node_id="deadbe01", role="ROUTER", region="US")
    report = build_adoption_report(
        live, existing=existing, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.role == "ROUTER"
    assert record.region == "US"


def test_adopted_record_first_time_adopt_with_unmapped_role_region_stays_blank(
    make_live, template
) -> None:
    """Regression test: a first-time adopt must not fabricate CLIENT/EU_868.

    With no existing row, adopted_record() starts from a fresh
    NodeRecord(), whose class defaults are role="CLIENT"/region="EU_868".
    When the live role/region is unrecognized (report.role/region == ""),
    those defaults must not be left in place as if they were observed --
    the record must end up genuinely blank, matching AdoptionReport's own
    "never guess" contract.
    """
    live = make_live(
        template, section_overrides={"lora": {"region": "MARS"}, "device": {"role": "SUPERVISOR"}}
    )
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    assert report.role == ""
    assert report.region == ""

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.role == ""
    assert record.region == ""


def test_adopted_record_preserves_hw_model_firmware_when_report_has_none(
    make_live, template
) -> None:
    """Regression test: a backup-only re-adopt must not blank hw_model/firmware.

    A ``mesh adopt --from-backup`` profile alone (no paired node-db
    export) reports hw_model/firmware_version as "" -- exactly like an
    unmapped live role/region, that must mean "this source did not
    report one," not "clear what we already know."
    """
    live = make_live(template)
    live = dataclasses.replace(live, hw_model="", hw_model_raw=None, firmware_version="")
    existing = NodeRecord(node_id="deadbe01", hw_model="TBEAM", firmware_version="2.6.11")
    report = build_adoption_report(
        live, existing=existing, public_keys={}, template=template, known_bad=frozenset()
    )
    assert report.hw_model == ""
    assert report.firmware_version == ""

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.hw_model == "TBEAM"
    assert record.firmware_version == "2.6.11"


def test_adopted_record_first_time_adopt_with_no_hw_model_firmware_stays_blank(
    make_live, template
) -> None:
    """A first-time adopt with no hw_model/firmware must record them as blank, not omit them."""
    live = make_live(template)
    live = dataclasses.replace(live, hw_model="", hw_model_raw=None, firmware_version="")
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.hw_model == ""
    assert record.firmware_version == ""


def test_adopted_record_writes_gps_from_report(make_live, template) -> None:
    """gps_lat/gps_lon/gps_alt are written when the report carries them (backup adopt only)."""
    live = make_live(template)
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    report = dataclasses.replace(report, gps_lat=52.0, gps_lon=21.0, gps_alt=100)

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.gps_lat == 52.0
    assert record.gps_lon == 21.0
    assert record.gps_alt == 100


def test_adopted_record_leaves_gps_untouched_when_report_has_none(make_live, template) -> None:
    """A re-adopt whose report carries no GPS (gps_lat is None) must not clear a recorded fix."""
    live = make_live(template)
    existing = NodeRecord(node_id="deadbe01", gps_lat=52.0, gps_lon=21.0, gps_alt=100)
    report = build_adoption_report(
        live, existing=existing, public_keys={}, template=template, known_bad=frozenset()
    )
    assert report.gps_lat is None

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.gps_lat == 52.0
    assert record.gps_lon == 21.0
    assert record.gps_alt == 100


def test_describe_appends_source_line_only_when_not_device(make_live, template) -> None:
    live = make_live(template)
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    assert not any(line.startswith("source:") for line in report.describe())

    backup_report = dataclasses.replace(report, source="backup: profile.cfg")
    lines = backup_report.describe()
    assert lines[-1] == "source: backup: profile.cfg"


def test_to_json_dict_includes_source(make_live, template) -> None:
    live = make_live(template)
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    assert report.to_json_dict()["source"] == "device"

    backup_report = dataclasses.replace(report, source="backup: profile.cfg")
    assert backup_report.to_json_dict()["source"] == "backup: profile.cfg"


def test_adopted_record_captures_ble_pin(make_live, template) -> None:
    live = make_live(
        template, section_overrides={"bluetooth": {"mode": "FIXED_PIN", "fixed_pin": 42}}
    )
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert record.ble_pin is not None
    assert record.ble_pin.get_secret_value() == "000042"


# ---------------------------------------------------------------------------
# AdoptionReport.to_json_dict / describe -- secret hygiene
# ---------------------------------------------------------------------------


def test_to_json_dict_default_never_contains_material(make_live, template, keypair_factory) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    payload = report.to_json_dict()

    assert all("material" not in entry for entry in payload["admin_keys"])


def test_to_json_dict_show_key_material_only_for_unregistered(
    make_live, template, keypair_factory
) -> None:
    registered = keypair_factory().public
    unregistered = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(registered, unregistered)))
    report = build_adoption_report(
        live,
        existing=None,
        public_keys={"ADMIN1_pub": registered},
        template=template,
        known_bad=frozenset(),
    )

    payload = report.to_json_dict(show_key_material=True)

    entries = {tuple(entry["refs"]): entry for entry in payload["admin_keys"]}
    assert "material" not in entries[("ADMIN1_pub",)]
    assert "material" in entries[()]
    decoded = base64.b64decode(entries[()]["material"])
    assert decoded == unregistered


def test_to_json_dict_malformed_admin_key_reports_material_error_not_crash(
    make_live, template
) -> None:
    """Regression test: a malformed-length admin key must degrade, never crash.

    detect.py applies no length check when reading security.admin_key
    off the device, so a malformed key is reachable in practice.
    encode_key() validates length and raises on mismatch --
    to_json_dict(show_key_material=True) must catch that per key rather
    than propagating and aborting the whole report, and must never
    silently emit a wrong/truncated encoding either.
    """
    live = make_live(template, security=make_security(admin_keys=(b"\x01\x02\x03",)))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    payload = report.to_json_dict(show_key_material=True)

    entry = payload["admin_keys"][0]
    assert "material" not in entry
    assert entry["material_error"].startswith("malformed key material: ")


def test_ble_pin_never_appears_in_json_or_describe(make_live, template) -> None:
    live = make_live(
        template, section_overrides={"bluetooth": {"mode": "FIXED_PIN", "fixed_pin": 123456}}
    )
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    assert report.ble_pin == "123456"

    payload = report.to_json_dict()
    assert payload["ble_pin_captured"] is True
    assert isinstance(payload["ble_pin_captured"], bool)
    assert "123456" not in str(payload)

    payload_with_material = report.to_json_dict(show_key_material=True)
    assert "123456" not in str(payload_with_material)

    lines = report.describe()
    assert "123456" not in "\n".join(lines)


def test_ble_pin_never_appears_in_report_repr(make_live, template) -> None:
    live = make_live(
        template, section_overrides={"bluetooth": {"mode": "FIXED_PIN", "fixed_pin": 482913}}
    )
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )
    assert report.ble_pin == "482913"

    assert "482913" not in repr(report)


def test_describe_never_contains_base64_key_material(make_live, template, keypair_factory) -> None:
    key = keypair_factory().public
    live = make_live(template, security=make_security(admin_keys=(key,)))
    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    text = "\n".join(report.describe())

    assert not BASE64_KEY_RE.search(text)


def test_describe_covers_existing_registered_vulnerable_and_managed(
    make_live, template, keypair_factory
) -> None:
    key = keypair_factory().public
    live = make_live(
        template,
        firmware_version="2.6.0",
        security=make_security(admin_keys=(key,), is_managed=True),
    )
    existing = NodeRecord(node_id="deadbe01")

    report = build_adoption_report(
        live,
        existing=existing,
        public_keys={"ADMIN1_pub": key},
        template=template,
        known_bad=frozenset(),
    )

    lines = report.describe()
    text = "\n".join(lines)

    assert any("already in database" in line for line in lines)
    assert any("registered as ADMIN1_pub" in line for line in lines)
    assert any("CVE-2025-52464" in line for line in lines)
    assert any("admin key" in line and "authorized" in line for line in lines)
    assert not BASE64_KEY_RE.search(text)


# ---------------------------------------------------------------------------
# persist_adoption
# ---------------------------------------------------------------------------


def test_persist_adoption_writes_own_keypair_as_captured(
    make_live, template, keys: KeyRepository, nodes: NodeRepository, keypair
) -> None:
    """``mesh adopt`` never generates key material -- only reads what a device already holds.

    Every keypair :func:`~meshprovision.provisioning.adopt.persist_adoption`
    writes must therefore carry ``KeyOrigin.CAPTURED``, never
    ``KeyOrigin.GENERATED`` -- the CVE-2025-52464 firmware-window
    suppression (:func:`~meshprovision.provisioning.pipeline.
    is_host_generated_key`) trusts ``GENERATED`` to mean "this host
    minted it," and an adopted, device-generated key on CVE-window
    firmware must still be evaluated as compromised.
    """
    live = make_live(template, security=make_security(keypair=keypair))
    report = build_adoption_report(
        live,
        existing=None,
        public_keys=keys.public_key_map(),
        template=template,
        known_bad=frozenset(),
    )
    now = datetime(2026, 1, 1, tzinfo=UTC)

    persist_adoption(report, live, nodes=nodes, keys=keys, channel=None, now=now)

    pub = keys.get(f"{live.node_id.hex}_pub")
    priv = keys.get(f"{live.node_id.hex}_priv")
    assert pub.origin is KeyOrigin.CAPTURED
    assert priv.origin is KeyOrigin.CAPTURED


def test_persist_adoption_mismatched_private_key_writes_public_only(
    make_live, template, keys: KeyRepository, nodes: NodeRepository, keypair_factory
) -> None:
    """An unproven device-reported private key must never reach the ``Keys`` sheet.

    ``build_adoption_report`` only sets ``own_private_key_captured`` when
    the device's reported private key actually derives its reported
    public key -- see :func:`~meshprovision.crypto.keys.public_key_matches`.
    A mismatched pair (e.g. an impostor replaying a real public key
    alongside key material of its own) must record the public half only,
    exactly like round 37's rule (C37-3) that a private key is only ever
    recorded with proof.
    """
    genuine = keypair_factory()
    mismatched_private = keypair_factory().private
    security = dataclasses.replace(make_security(keypair=genuine), private_key=mismatched_private)
    live = make_live(template, security=security)

    report = build_adoption_report(
        live,
        existing=None,
        public_keys=keys.public_key_map(),
        template=template,
        known_bad=frozenset(),
    )

    assert report.own_public_key_captured is True
    assert report.own_private_key_captured is False
    assert any("does not derive its public key" in warning for warning in report.warnings)

    now = datetime(2026, 1, 1, tzinfo=UTC)
    persist_adoption(report, live, nodes=nodes, keys=keys, channel=None, now=now)

    pub = keys.get(f"{live.node_id.hex}_pub")
    assert pub.origin is KeyOrigin.CAPTURED
    assert keys.find(f"{live.node_id.hex}_priv") is None


def test_persist_adoption_matching_keypair_still_writes_private(
    make_live, template, keys: KeyRepository, nodes: NodeRepository, keypair
) -> None:
    """A genuinely matching keypair is unaffected -- no regression on the normal case."""
    live = make_live(template, security=make_security(keypair=keypair))

    report = build_adoption_report(
        live,
        existing=None,
        public_keys=keys.public_key_map(),
        template=template,
        known_bad=frozenset(),
    )

    assert report.own_private_key_captured is True
    assert not any("does not derive its public key" in warning for warning in report.warnings)

    now = datetime(2026, 1, 1, tzinfo=UTC)
    persist_adoption(report, live, nodes=nodes, keys=keys, channel=None, now=now)

    assert keys.get(f"{live.node_id.hex}_priv").origin is KeyOrigin.CAPTURED


def test_persist_adoption_admin_bearing_public_only_row_rejects_mismatched_private_key(
    make_live, template, keys: KeyRepository, nodes: NodeRepository, keypair_factory
) -> None:
    """An admin-bearing node whose row is public-only must stay that way against a bad claim.

    This is exactly the state round 37's documented same-device recovery
    (``mesh admin import --overwrite X=...``) leaves an admin node in: a
    ``Keys`` sheet row holding only ``X_pub``. A device claiming to be
    ``X`` and reporting ``X``'s (public) key alongside a private key that
    does not derive it must not get that private key recorded -- doing so
    would otherwise let an impostor pin an unproven ``_priv`` row onto the
    fleet's admin identity.
    """
    genuine = keypair_factory()
    node_id_hex = "deadbe01"
    keys.upsert(
        KeyRecord.from_material(
            node_id_hex,
            KeyType.ADMIN_PUBLIC,
            genuine.public,
            origin=KeyOrigin.CAPTURED,
            created_ts=datetime(2025, 1, 1, tzinfo=UTC),
        )
    )
    nodes.upsert(NodeRecord(node_id=node_id_hex, management=ManagementMode.TEMPLATE))

    mismatched_private = keypair_factory().private
    security = dataclasses.replace(make_security(keypair=genuine), private_key=mismatched_private)
    live = make_live(template, node_id=node_id_hex, security=security)

    report = build_adoption_report(
        live,
        existing=nodes.get(node_id_hex),
        public_keys=keys.public_key_map(),
        template=template,
        known_bad=frozenset(),
    )
    assert report.own_private_key_captured is False

    now = datetime(2026, 1, 1, tzinfo=UTC)
    persist_adoption(report, live, nodes=nodes, keys=keys, channel=None, now=now)

    assert keys.find(f"{node_id_hex}_priv") is None
    assert keys.get(f"{node_id_hex}_pub").material() == genuine.public


# ---------------------------------------------------------------------------
# check_stale_private_key / persist_adoption's stale-_priv guard
# ---------------------------------------------------------------------------

_STALE_NODE = "deadbe01"


def _public_only(kp: KeyPair) -> LiveSecurity:
    return dataclasses.replace(make_security(keypair=kp), private_key=None)


def _seed_keypair(keys: KeyRepository, kp: KeyPair) -> None:
    for record in KeyRecord.for_keypair(_STALE_NODE, kp, origin=KeyOrigin.CAPTURED):
        keys.upsert(record)


def test_check_stale_private_key_refuses_a_private_row_that_does_not_derive_the_live_key(
    make_live, template, keys: KeyRepository, keypair_factory
) -> None:
    """A public-only re-adopt after a re-key must not strand the old ``_priv`` row.

    Previously the new ``_pub`` was recorded beside the old ``_priv``, which
    ``mesh db verify`` then rated an inconsistent keypair.
    """
    old, new = keypair_factory(), keypair_factory()
    _seed_keypair(keys, old)
    live = make_live(template, node_id=_STALE_NODE, security=_public_only(new))

    with pytest.raises(AdoptionRefusedError) as exc_info:
        adopt_mod.check_stale_private_key(keys, live)

    message = str(exc_info.value)
    assert f"{_STALE_NODE}_priv holds the private key of a different public key" in message
    assert exc_info.value.node_id == live.node_id.display
    assert exc_info.value.hint is not None
    assert "mesh db backup" in exc_info.value.hint
    assert "--force" not in exc_info.value.hint


def test_check_stale_private_key_refuses_when_the_private_row_cannot_be_derived(
    make_live, template, keys: KeyRepository, keypair_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``_priv`` row whose public key cannot be derived is refused, never trusted.

    Unreachable through the product today (every admitted row is 32 bytes,
    and any 32 bytes is a valid X25519 private key), so the derivation is
    forced to fail.
    """
    old, new = keypair_factory(), keypair_factory()
    _seed_keypair(keys, old)

    def _undecodable(_private: object) -> bytes:
        raise KeyMaterialError("simulated undecodable private key", reason="simulated")

    monkeypatch.setattr(adopt_mod.crypto_keys, "public_from_private", _undecodable)
    live = make_live(template, node_id=_STALE_NODE, security=_public_only(new))

    with pytest.raises(AdoptionRefusedError) as exc_info:
        adopt_mod.check_stale_private_key(keys, live)

    assert f"{_STALE_NODE}_priv holds malformed key material" in str(exc_info.value)


@pytest.mark.parametrize("case", ["no_private_row", "deriving_private_row", "proven_live_private"])
def test_check_stale_private_key_allows(
    make_live, template, keys: KeyRepository, keypair_factory, case: str
) -> None:
    old, new = keypair_factory(), keypair_factory()
    if case == "no_private_row":
        security = _public_only(new)
    elif case == "deriving_private_row":
        _seed_keypair(keys, new)
        security = _public_only(new)
    else:
        _seed_keypair(keys, old)
        security = make_security(keypair=new)
    live = make_live(template, node_id=_STALE_NODE, security=security)

    adopt_mod.check_stale_private_key(keys, live)


def test_check_stale_private_key_ignores_an_all_zero_live_public_key(
    make_live, template, keys: KeyRepository, keypair_factory
) -> None:
    """An all-zero public key is "no key": nothing is recorded, so no ``_priv`` row is stranded."""
    _seed_keypair(keys, keypair_factory())
    live = make_live(template, node_id=_STALE_NODE, security=LiveSecurity(public_key=bytes(32)))

    adopt_mod.check_stale_private_key(keys, live)


def test_persist_adoption_never_records_an_all_zero_public_key(
    make_live, template, keys: KeyRepository, nodes: NodeRepository
) -> None:
    live = make_live(template, node_id=_STALE_NODE, security=LiveSecurity(public_key=bytes(32)))
    report = build_adoption_report(
        live,
        existing=None,
        public_keys=keys.public_key_map(),
        template=template,
        known_bad=frozenset(),
    )

    persist_adoption(
        report, live, nodes=nodes, keys=keys, channel=None, now=datetime(2026, 1, 1, tzinfo=UTC)
    )

    assert keys.find(f"{_STALE_NODE}_pub") is None
    assert nodes.find(live.node_id) is not None


def test_persist_adoption_refuses_a_stale_private_key_before_writing(
    make_live, template, keys: KeyRepository, nodes: NodeRepository, keypair_factory
) -> None:
    """The invariant holds even for a caller that skipped ``check_stale_private_key``."""
    old, new = keypair_factory(), keypair_factory()
    _seed_keypair(keys, old)
    live = make_live(template, node_id=_STALE_NODE, security=_public_only(new))
    report = build_adoption_report(
        live,
        existing=None,
        public_keys=keys.public_key_map(),
        template=template,
        known_bad=frozenset(),
    )

    with pytest.raises(AdoptionRefusedError):
        persist_adoption(
            report, live, nodes=nodes, keys=keys, channel=None, now=datetime(2026, 1, 1, tzinfo=UTC)
        )

    assert keys.get(f"{_STALE_NODE}_pub").material() == old.public
    assert keys.get(f"{_STALE_NODE}_priv").secret().reveal() == old.private.reveal()
    assert nodes.find(live.node_id) is None


# ---------------------------------------------------------------------------
# device facts: hardware id, region table, notifications
# ---------------------------------------------------------------------------

_HW_A = "0a" * 16
_HW_B = "0b" * 16


def test_adopt_records_the_hardware_id_and_reports_a_change(make_live, template) -> None:
    from meshprovision.provisioning.device_notices import DeviceNotification

    live = dataclasses.replace(make_live(template, security=make_security()), device_id=_HW_B)
    existing = NodeRecord(node_id=live.node_id.hex, device_id=_HW_A)

    report = build_adoption_report(
        live, existing=existing, public_keys={}, template=template, known_bad=frozenset()
    )
    notice = DeviceNotification(type_number=0, type=None, level="INFO", message="hi")
    report = dataclasses.replace(report, device_notifications=(notice,))

    assert any(f"device_id {_HW_B} differs from the {_HW_A}" in w for w in report.warnings)
    assert adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC)).device_id == _HW_B
    document = report.to_json_dict()
    assert document["device_id"] == _HW_B
    assert document["region_table_differences"] == []
    assert document["device_notifications"] == [
        {"type": None, "type_number": 0, "level": "INFO", "message": "hi"}
    ]
    assert "device notification: untyped (INFO): hi" in report.describe()


def test_adopt_never_compares_a_native_node_s_hardware_id(make_live, template) -> None:
    """R82 T10: a Portduino id is configured or a host MAC; a change is no warning."""
    live = dataclasses.replace(
        make_live(template, security=make_security()), device_id=_HW_B, hw_model="PORTDUINO"
    )
    existing = NodeRecord(node_id=live.node_id.hex, device_id=_HW_A)

    report = build_adoption_report(
        live, existing=existing, public_keys={}, template=template, known_bad=frozenset()
    )

    assert not any("device_id" in w for w in report.warnings)


def test_adopt_keeps_a_recorded_hardware_id_the_device_does_not_report(make_live, template) -> None:
    live = make_live(template, security=make_security())
    existing = NodeRecord(node_id=live.node_id.hex, device_id=_HW_A)

    report = build_adoption_report(
        live, existing=existing, public_keys={}, template=template, known_bad=frozenset()
    )

    assert not any("device_id" in w for w in report.warnings)
    assert report.to_json_dict()["device_id"] is None
    assert adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC)).device_id == _HW_A


def test_adopt_records_and_shows_the_firmware_build(make_live, template) -> None:
    live = dataclasses.replace(
        make_live(template, security=make_security()),
        build_env="seeed_solar-tiny-router",
        bootloader_version="2.6.3",
    )

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert (record.build_env, record.bootloader_version) == ("seeed_solar-tiny-router", "2.6.3")
    document = report.to_json_dict()
    assert document["build_env"] == "seeed_solar-tiny-router"
    assert document["bootloader_version"] == "2.6.3"
    assert document["lora_ota"] == "node"
    assert (
        "firmware build: seeed_solar-tiny-router (LoRaOTA: node), bootloader 2.6.3"
        in report.describe()
    )


def test_adopt_keeps_a_recorded_build_the_device_does_not_report(make_live, template) -> None:
    live = make_live(template, security=make_security())
    existing = NodeRecord(node_id=live.node_id.hex, build_env="rak4631", bootloader_version="0.9.2")

    report = build_adoption_report(
        live, existing=existing, public_keys={}, template=template, known_bad=frozenset()
    )

    record = adopted_record(report, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert (record.build_env, record.bootloader_version) == ("rak4631", "0.9.2")
    document = report.to_json_dict()
    assert document["build_env"] is None
    assert document["bootloader_version"] is None
    assert document["lora_ota"] is None
    assert not any("firmware build" in line for line in report.describe())


def test_adopt_reports_a_differing_region_table(make_live, template) -> None:
    from types import MappingProxyType

    from meshprovision.provisioning.detect import RegionPresetGroup

    table = MappingProxyType({"US": RegionPresetGroup(("LONG_FAST",), "LONG_FAST")})
    live = dataclasses.replace(make_live(template, security=make_security()), region_presets=table)

    report = build_adoption_report(
        live, existing=None, public_keys={}, template=template, known_bad=frozenset()
    )

    assert report.region_table_differences
    assert any(w.startswith("the device's own region table differs") for w in report.warnings)

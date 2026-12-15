"""The pre-flight mesh key check of one device's key, and the fleet key summary for health."""

from __future__ import annotations

import dataclasses
import hashlib

import pytest

from meshprovision.crypto.redact import fingerprint
from meshprovision.health.history import DAY_SECONDS, HOUR_SECONDS, floor_hour
from meshprovision.network.freshness import RegionAge
from meshprovision.network.keycheck import (
    ACTIVE_WINDOW_SECONDS,
    FleetKeySummary,
    MeshKeyCheck,
    MeshVerdict,
    check_device_key,
    summarize_fleet,
)
from meshprovision.network.keys import (
    MIGRATION_MAX_GAP_SECONDS,
    FindingKind,
    FleetKey,
    KeyFinding,
    KeySeen,
    Severity,
    scan_keys,
)
from tests.unit.network_fixtures import FRIEND_IDS, FRIEND_NOW, friend_sightings

pytestmark = pytest.mark.unit

_DIGEST = fingerprint(hashlib.sha256(b"device").digest(), chars=16)
_OTHER_DIGEST = "sha256:" + "1" * 16
_DEVICE = "d0000a01"
_NOW = FRIEND_NOW
_H = floor_hour(_NOW)
_PL = (RegionAge("PL", _NOW, stale=False),)


def _at(node: str, first: float, last: float, *, derived: bool = False) -> KeySeen:
    hours = tuple(range(floor_hour(first), floor_hour(last) + 1, HOUR_SECONDS))
    return KeySeen(node, _DIGEST, first, last, hours, derived=derived)


def _check(
    *seen: KeySeen,
    node: str = _DEVICE,
    derived: bool = False,
    fleet: tuple[str, ...] = (),
    ages: tuple[RegionAge, ...] = _PL,
    region: str = "PL",
) -> MeshKeyCheck:
    return check_device_key(
        {region: seen},
        node=node,
        digest=_DIGEST,
        derived=derived,
        fleet=fleet,
        ages=ages,
        now=_NOW,
    )


def test_the_active_window_is_twelve_hours() -> None:
    assert ACTIVE_WINDOW_SECONDS == 12 * HOUR_SECONDS


def test_one_key_on_thirteen_other_ids_is_a_critical_clone() -> None:
    seen = friend_sightings(_DIGEST)

    check = _check(*seen)

    assert check.verdict is MeshVerdict.CLONE
    assert check.severity is Severity.CRITICAL
    assert check.compromised
    assert check.others == FRIEND_IDS
    assert check.first == min(entry.first for entry in seen)
    assert check.last == max(entry.last for entry in seen)
    assert check.fleet_others == ()
    assert check.regions == ("PL",)
    assert check.digest == _DIGEST
    assert check.ages == _PL


def test_the_device_being_one_of_the_thirteen_is_still_a_clone_of_the_twelve() -> None:
    check = _check(*friend_sightings(_DIGEST), node=FRIEND_IDS[0])

    assert check.verdict is MeshVerdict.CLONE
    assert check.others == FRIEND_IDS[1:]


def test_the_thirteen_heard_while_the_device_was_heard_elsewhere_in_time_is_a_clone() -> None:
    own = _at(_DEVICE, _NOW - 40 * DAY_SECONDS, _NOW - 39 * DAY_SECONDS)

    assert _check(own, *friend_sightings(_DIGEST)).verdict is MeshVerdict.CLONE


def test_alternating_with_another_id_without_a_shared_hour_is_a_clone() -> None:
    long_ago = _H - 3 * DAY_SECONDS
    own = KeySeen(
        _DEVICE,
        _DIGEST,
        long_ago + 10,
        long_ago + 2 * HOUR_SECONDS + 20,
        (long_ago, long_ago + 2 * HOUR_SECONDS),
    )
    other = _at("b0000001", long_ago + HOUR_SECONDS + 10, long_ago + HOUR_SECONDS + 20)

    check = _check(own, other)

    assert check.verdict is MeshVerdict.CLONE
    assert check.severity is Severity.CRITICAL


def test_no_other_id_with_the_key_is_not_seen() -> None:
    own = _at(_DEVICE, _NOW - HOUR_SECONDS, _NOW - 60)
    unrelated = KeySeen("b0000001", _OTHER_DIGEST, _NOW - 60, _NOW - 30, (_H,))

    check = _check(own, unrelated)

    assert check.verdict is MeshVerdict.NOT_SEEN
    assert check.severity is None
    assert not check.compromised
    assert check.others == ()
    assert (check.first, check.last) == (None, None)


def test_nothing_stored_anywhere_is_no_data() -> None:
    check = _check(ages=(RegionAge("PL", None, stale=True),))

    assert check.verdict is MeshVerdict.NO_DATA
    assert check.severity is None


def test_no_region_at_all_is_no_data() -> None:
    check = check_device_key(
        {}, node=_DEVICE, digest=_DIGEST, derived=False, fleet=(), ages=(), now=_NOW
    )

    assert check.verdict is MeshVerdict.NO_DATA


def test_stored_sightings_with_an_unreadable_state_are_data() -> None:
    unrelated = KeySeen("b0000001", _OTHER_DIGEST, _NOW - 60, _NOW - 30, (_H,))

    check = _check(unrelated, ages=(RegionAge("PL", None, stale=True),))

    assert check.verdict is MeshVerdict.NOT_SEEN


def test_an_unreadable_state_judges_activity_against_now() -> None:
    other = _at("b0000001", _NOW - 2 * HOUR_SECONDS, _NOW - HOUR_SECONDS)

    check = _check(other, ages=(RegionAge("PL", None, stale=True),))

    assert check.verdict is MeshVerdict.CLONE


@pytest.mark.parametrize(
    ("gap", "verdict", "severity"),
    [
        (6 * DAY_SECONDS, MeshVerdict.MIGRATION, Severity.INFO),
        (MIGRATION_MAX_GAP_SECONDS, MeshVerdict.MIGRATION, Severity.INFO),
        (MIGRATION_MAX_GAP_SECONDS + 1, MeshVerdict.HANDOVER, Severity.WARNING),
        (8 * DAY_SECONDS, MeshVerdict.HANDOVER, Severity.WARNING),
    ],
)
def test_the_old_non_derived_id_before_a_key_derived_device_is_a_migration(
    gap: float, verdict: MeshVerdict, severity: Severity
) -> None:
    own = _at(_DEVICE, _NOW - 2 * DAY_SECONDS, _NOW - 60, derived=True)
    old = _at("b0000001", own.first - gap - HOUR_SECONDS, own.first - gap)

    check = _check(own, old, derived=True)

    assert (check.verdict, check.severity) == (verdict, severity)


def test_a_migration_needs_the_device_heard() -> None:
    old = _at("b0000001", _NOW - 5 * DAY_SECONDS, _NOW - 4 * DAY_SECONDS)

    assert _check(old, derived=True).verdict is MeshVerdict.HANDOVER


def test_a_migration_needs_the_other_id_not_derived() -> None:
    own = _at(_DEVICE, _NOW - 2 * DAY_SECONDS, _NOW - 60, derived=True)
    old = _at("b0000001", own.first - 3 * DAY_SECONDS, own.first - 2 * DAY_SECONDS, derived=True)

    assert _check(own, old, derived=True).verdict is MeshVerdict.HANDOVER


def test_a_migration_needs_the_device_key_derived() -> None:
    own = _at(_DEVICE, _NOW - 2 * DAY_SECONDS, _NOW - 60)
    old = _at("b0000001", own.first - 3 * DAY_SECONDS, own.first - 2 * DAY_SECONDS)

    assert _check(own, old).verdict is MeshVerdict.HANDOVER


def test_a_migration_needs_exactly_one_other_id() -> None:
    own = _at(_DEVICE, _NOW - 2 * DAY_SECONDS, _NOW - 60, derived=True)
    old = _at("b0000001", own.first - 4 * DAY_SECONDS, own.first - 3 * DAY_SECONDS)
    older = _at("b0000002", own.first - 6 * DAY_SECONDS, own.first - 5 * DAY_SECONDS)

    assert _check(own, old, older, derived=True).verdict is MeshVerdict.HANDOVER


def test_the_old_id_still_active_while_a_derived_device_is_unheard_is_ambiguous() -> None:
    old = _at("b0000001", _NOW - 2 * DAY_SECONDS, _NOW - HOUR_SECONDS)

    check = _check(old, derived=True)

    assert check.verdict is MeshVerdict.AMBIGUOUS
    assert check.severity is Severity.WARNING
    assert not check.compromised


def test_an_active_other_id_with_a_non_derived_device_is_a_clone() -> None:
    other = _at("b0000001", _NOW - 2 * DAY_SECONDS, _NOW - HOUR_SECONDS)

    assert _check(other).verdict is MeshVerdict.CLONE


def test_an_active_derived_other_id_is_a_clone_even_for_a_derived_device() -> None:
    other = _at("b0000001", _NOW - 2 * DAY_SECONDS, _NOW - HOUR_SECONDS, derived=True)

    assert _check(other, derived=True).verdict is MeshVerdict.CLONE


def test_two_active_other_ids_for_an_unheard_derived_device_are_a_clone() -> None:
    first = _at("b0000001", _NOW - 5 * DAY_SECONDS, _NOW - 4 * DAY_SECONDS)
    active = _at("b0000002", _NOW - 2 * HOUR_SECONDS, _NOW - HOUR_SECONDS)

    assert _check(first, active, derived=True).verdict is MeshVerdict.CLONE


def test_an_active_other_id_while_a_derived_device_is_heard_is_a_clone() -> None:
    own = _at(_DEVICE, _NOW - 10 * DAY_SECONDS, _NOW - 9 * DAY_SECONDS, derived=True)
    other = _at("b0000001", _NOW - 2 * HOUR_SECONDS, _NOW - HOUR_SECONDS)

    assert _check(own, other, derived=True).verdict is MeshVerdict.CLONE


@pytest.mark.parametrize(
    ("quiet_for", "verdict"),
    [
        (ACTIVE_WINDOW_SECONDS, MeshVerdict.CLONE),
        (ACTIVE_WINDOW_SECONDS + 1, MeshVerdict.HANDOVER),
    ],
)
def test_the_active_window_runs_back_from_the_regions_fetch(
    quiet_for: float, verdict: MeshVerdict
) -> None:
    fetched = _NOW - 3 * DAY_SECONDS
    other = _at("b0000001", fetched - 2 * DAY_SECONDS, fetched - quiet_for)

    check = _check(other, ages=(RegionAge("PL", fetched, stale=False),))

    assert check.verdict is verdict


def test_a_quiet_other_id_is_a_hand_over_with_when_it_was_last_heard() -> None:
    other = _at("b0000001", _NOW - 5 * DAY_SECONDS, _NOW - 4 * DAY_SECONDS)

    check = _check(other)

    assert check.verdict is MeshVerdict.HANDOVER
    assert check.severity is Severity.WARNING
    assert check.last == other.last
    assert check.first == other.first


def test_our_own_fleet_ids_holding_the_key_are_left_to_the_database_checks() -> None:
    ours = _at("d00000bc", _NOW - 2 * HOUR_SECONDS, _NOW - HOUR_SECONDS)

    check = _check(ours, fleet=("d00000bc", _DEVICE))

    assert check.verdict is MeshVerdict.NOT_SEEN
    assert check.fleet_others == ("d00000bc",)
    assert check.others == ()


def test_regions_are_merged() -> None:
    in_pl = _at("b0000001", _NOW - 2 * HOUR_SECONDS, _NOW - HOUR_SECONDS)
    in_de = _at("b0000002", _NOW - 2 * HOUR_SECONDS, _NOW - HOUR_SECONDS + 30)
    ages = (RegionAge("PL", _NOW, stale=False), RegionAge("DE", _NOW, stale=False))

    check = check_device_key(
        {"PL": (in_pl,), "DE": (in_de,), "CZ": ()},
        node=_DEVICE,
        digest=_DIGEST,
        derived=False,
        fleet=(),
        ages=ages,
        now=_NOW,
    )

    assert check.verdict is MeshVerdict.CLONE
    assert check.others == ("b0000001", "b0000002")
    assert check.regions == ("DE", "PL")


def test_one_id_heard_in_two_regions_counts_once() -> None:
    old = _at("b0000001", _NOW - 5 * DAY_SECONDS, _NOW - 4 * DAY_SECONDS)
    ages = (RegionAge("PL", _NOW, stale=False), RegionAge("DE", _NOW, stale=False))

    check = check_device_key(
        {"PL": (old,), "DE": (old,)},
        node=_DEVICE,
        digest=_DIGEST,
        derived=False,
        fleet=(),
        ages=ages,
        now=_NOW,
    )

    assert check.verdict is MeshVerdict.HANDOVER
    assert check.others == ("b0000001",)


def test_the_check_holds_no_key_bytes() -> None:
    for item in dataclasses.fields(MeshKeyCheck):
        assert "bytes" not in str(item.type)


def _finding(kind: FindingKind, severity: Severity, *nodes: str, fleet: bool) -> KeyFinding:
    return KeyFinding(kind, severity, _DIGEST, nodes, fleet)


def test_the_fleet_summary_counts_fleet_findings_once_across_regions() -> None:
    elsewhere = scan_keys(
        friend_sightings(_DIGEST, FRIEND_IDS[:2]),
        (FleetKey(_DEVICE, _DIGEST),),
        start=_NOW - 30 * DAY_SECONDS,
    )
    clone = scan_keys(
        (_at("d00000bc", _NOW - 7200, _NOW - 60), _at("b0000009", _NOW - 7200, _NOW - 60)),
        (FleetKey("d00000bc"),),
        start=_NOW - 30 * DAY_SECONDS,
    )
    outsiders = scan_keys(
        friend_sightings(_OTHER_DIGEST, FRIEND_IDS), (), start=_NOW - 30 * DAY_SECONDS
    )

    summary = summarize_fleet({"PL": elsewhere, "DE": elsewhere, "CZ": outsiders}, _PL)

    assert summary.our_key_elsewhere == 2
    assert summary.clones_with_ours == 0
    assert summary.critical == 2
    assert summary.checked
    assert all(f.fleet for f in summary.findings)
    assert summary.ages == _PL

    both = summarize_fleet({"PL": elsewhere, "DE": clone}, _PL)

    assert (both.our_key_elsewhere, both.clones_with_ours, both.critical) == (2, 1, 3)


def test_the_fleet_summary_counts_our_ids_with_other_keys_and_skips_migrations() -> None:
    other_key = KeySeen(_DEVICE, _OTHER_DIGEST, _NOW - 600, _NOW - 60, (_H,))
    scan = scan_keys((other_key,), (FleetKey(_DEVICE, _DIGEST, derived=True),), start=0)
    migration = _finding(FindingKind.MIGRATION, Severity.INFO, _DEVICE, "b0000001", fleet=True)

    summary = summarize_fleet({"PL": scan}, _PL)

    assert summary.other_key_on_ours == 1
    assert summary.critical == 1
    assert migration not in summary.findings
    assert summary.our_key_elsewhere == 0


def test_the_fleet_summary_without_any_data_is_not_checked() -> None:
    summary = summarize_fleet({}, (RegionAge("PL", None, stale=True),))

    assert summary == FleetKeySummary(
        our_key_elsewhere=0,
        clones_with_ours=0,
        other_key_on_ours=0,
        critical=0,
        findings=(),
        ages=(RegionAge("PL", None, stale=True),),
        checked=False,
    )

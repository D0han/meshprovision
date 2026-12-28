"""The key scan: sightings from advertised keys, and every finding rule."""

from __future__ import annotations

import hashlib
import zlib
from typing import Final

import pytest

from meshprovision.crypto.known_bad_keys import SMALL_ORDER_POINTS
from meshprovision.crypto.redact import fingerprint
from meshprovision.health.history import HOUR_SECONDS, floor_hour
from meshprovision.network import render
from meshprovision.network.keys import (
    MAX_KEY_HOURS,
    MIGRATION_MAX_GAP_SECONDS,
    FindingKind,
    FleetKey,
    KeyAudit,
    KeyCoverage,
    KeyFinding,
    KeySeen,
    Severity,
    coverage,
    fleet_key,
    heard_together,
    merge_seen,
    observe,
    scan_keys,
    short_digest,
)
from meshprovision.network.rawpackets import AdvertisedKey
from meshprovision.nodeid import NodeId, key_derived_id
from tests.unit.network_fixtures import FRIEND_IDS, FRIEND_NOW, NOW, friend_sightings

pytestmark = pytest.mark.unit

_H = floor_hour(NOW)
_START = NOW - 30 * 24 * 3600
_KEY = hashlib.sha256(b"key").digest()
_DIGEST = fingerprint(_KEY, chars=16)


def _seen(node: str, digest: str = _DIGEST, *hours: int, derived: bool = False) -> KeySeen:
    spread = hours or (_H,)
    return KeySeen(
        node=node,
        digest=digest,
        first=min(spread) + 10,
        last=max(spread) + 20,
        hours=tuple(sorted(spread)),
        derived=derived,
    )


def _advert(node: int, key: bytes, time: float, short: str = "AB") -> AdvertisedKey:
    return AdvertisedKey(time, NodeId(node), key, short, "HELTEC_V3", "ROUTER")


def test_observe_groups_a_fetch_by_node_and_key_and_audits_each_key() -> None:
    weak = SMALL_ORDER_POINTS[1]
    adverts = [
        _advert(0xAB1A2B57, _KEY, NOW - 7200, "old"),
        _advert(0xAB1A2B57, _KEY, NOW - 60, "new"),
        _advert(0x11111111, weak, NOW - 60),
    ]

    seen = observe(adverts, known_bad=frozenset())

    assert seen[0] == KeySeen(
        node="11111111",
        digest=fingerprint(weak, chars=16),
        first=NOW - 60,
        last=NOW - 60,
        hours=(floor_hour(NOW - 60),),
        short_name="AB",
        hw_model="HELTEC_V3",
        role="ROUTER",
        derived=False,
        audit=KeyAudit(Severity.CRITICAL, ("low_entropy", "small_order")),
    )
    mine = seen[1]
    assert (mine.node, mine.first, mine.last, mine.short_name, mine.audit) == (
        "ab1a2b57",
        NOW - 7200,
        NOW - 60,
        "new",
        None,
    )
    assert mine.hours == (floor_hour(NOW - 7200), floor_hour(NOW - 60))
    assert _KEY.hex() not in repr(seen)


def test_observe_passes_the_blocklist_to_the_audit() -> None:
    (seen,) = observe([_advert(0xAB1A2B57, _KEY, NOW)], known_bad=frozenset({_KEY}))

    assert seen.audit == KeyAudit(Severity.CRITICAL, ("blocklist",))


def test_an_id_derived_from_its_key_is_recognised() -> None:
    derived = zlib.crc32(_KEY)

    seen = observe([_advert(derived, _KEY, NOW), _advert(1, _KEY, NOW)], known_bad=frozenset())

    assert [entry.derived for entry in seen] == [False, True]
    assert fleet_key(f"{derived:08x}", _KEY) == FleetKey(f"{derived:08x}", _DIGEST, True)
    assert fleet_key("00000001", None) == FleetKey("00000001")


def test_merge_keeps_the_span_every_hour_and_the_latest_names() -> None:
    old = KeySeen("ab1a2b57", _DIGEST, 100.0, 3600.0, (0,), "Old", None, None, False, None)
    audit = KeyAudit(Severity.WARNING, ("monotonic",))
    new = KeySeen("ab1a2b57", _DIGEST, 7300.0, 7400.0, (7200,), "New", "X", "ROUTER", False, audit)

    assert merge_seen(old, new) == KeySeen(
        "ab1a2b57", _DIGEST, 100.0, 7400.0, (0, 7200), "New", "X", "ROUTER", False, audit
    )
    assert merge_seen(new, old) == merge_seen(old, new)


def test_merge_keeps_only_the_newest_168_hours() -> None:
    old = _seen("ab1a2b57", _DIGEST, *(i * HOUR_SECONDS for i in range(100)))
    new = _seen("ab1a2b57", _DIGEST, *(i * HOUR_SECONDS for i in range(100, 200)))

    assert merge_seen(old, new).hours == tuple(i * HOUR_SECONDS for i in range(32, 200))


def test_the_short_digest_is_the_usual_fingerprint() -> None:
    assert short_digest(_DIGEST) == fingerprint(_KEY)


def _kinds(
    *seen: KeySeen, fleet: tuple[FleetKey, ...] = ()
) -> list[tuple[str, str, tuple[str, ...], bool]]:
    scan = scan_keys(seen, fleet, start=_START)
    return [(f.kind.value, f.severity.value, f.nodes, f.fleet) for f in scan.findings]


def test_nothing_shared_nothing_found() -> None:
    assert _kinds(_seen("a"), _seen("b", "sha256:" + "1" * 16)) == []


def test_two_ids_in_the_same_hour_are_a_clone() -> None:
    assert _kinds(_seen("a", _DIGEST, _H), _seen("b", _DIGEST, _H, _H - HOUR_SECONDS)) == [
        ("clone", "critical", ("b", "a"), False)
    ]


def test_ids_that_alternate_are_a_clone() -> None:
    a = _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS, _H - HOUR_SECONDS)
    b = _seen("b", _DIGEST, _H - 2 * HOUR_SECONDS)

    assert _kinds(a, b)[0][:2] == ("clone", "critical")


def test_ids_one_after_another_are_a_hand_over() -> None:
    a = _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS, _H - 2 * HOUR_SECONDS)
    b = _seen("b", _DIGEST, _H - HOUR_SECONDS, _H)

    scan = scan_keys((a, b), (), start=_START)

    assert scan.findings == (
        KeyFinding(FindingKind.HANDOVER, Severity.WARNING, _DIGEST, ("a", "b"), False, (), a.last),
    )


def test_the_key_derived_id_after_the_old_one_is_a_migration() -> None:
    old = _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS)
    new = _seen("b", _DIGEST, _H, derived=True)

    assert _kinds(old, new) == [("migration", "info", ("a", "b"), False)]


@pytest.mark.parametrize(
    "derived_first", [pytest.param(True, id="old-derived"), pytest.param(False, id="none-derived")]
)
def test_without_exactly_the_newest_derived_it_is_a_hand_over(derived_first: bool) -> None:
    old = _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS, derived=derived_first)
    new = _seen("b", _DIGEST, _H)

    assert _kinds(old, new)[0][0] == "handover"


def test_a_derived_id_heard_before_the_old_one_stopped_is_no_migration() -> None:
    old = KeySeen("a", _DIGEST, _H - 7200.0, _H + 100.0, (_H - 7200,))
    new = KeySeen("b", _DIGEST, _H + 50.0, _H + 60.0, (_H + 3600,), derived=True)

    assert _kinds(old, new)[0][0] == "handover"


def test_a_clone_with_one_of_ours_involves_the_fleet() -> None:
    found = _kinds(_seen("a"), _seen("b"), fleet=(FleetKey("a"),))

    assert found == [("clone", "critical", ("a", "b"), True)]
    assert scan_keys((_seen("a"), _seen("b")), (FleetKey("a"),), start=_START).fleet_critical


def test_our_database_key_on_another_id_is_critical() -> None:
    found = _kinds(_seen("b"), fleet=(FleetKey("a", _DIGEST),))

    assert found == [("our-key-elsewhere", "critical", ("a", "b"), True)]


def test_our_key_on_its_derived_id_after_our_node_went_quiet_is_a_migration() -> None:
    old = _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS)
    new = _seen("b", _DIGEST, _H, derived=True)

    assert _kinds(old, new, fleet=(FleetKey("a", _DIGEST),)) == [
        ("migration", "info", ("a", "b"), True)
    ]


def test_our_key_on_its_derived_id_without_our_node_heard_is_critical() -> None:
    new = _seen("b", _DIGEST, _H, derived=True)

    scan = scan_keys((new,), (FleetKey("a", _DIGEST),), start=_START)

    assert [(f.kind.value, f.severity.value, f.unheard) for f in scan.findings] == [
        ("our-key-elsewhere", "critical", True)
    ]
    assert scan.fleet_critical


def test_our_key_unheard_on_its_derived_id_names_the_renumber_command() -> None:
    finding = KeyFinding(
        FindingKind.OUR_KEY_ELSEWHERE, Severity.CRITICAL, _DIGEST, ("a", "b"), True, unheard=True
    )

    assert render._finding_text(finding, {}) == (
        "a's database key is advertised by b, the id derived from it, while a was not heard: "
        "if a moved to firmware 2.8, run `mesh db renumber a`; otherwise it is a clone"
    )


def test_our_key_on_its_derived_id_long_after_our_node_went_quiet_is_critical() -> None:
    """rs87 L1: 25 days of silence, then the derived id: a clone looks the same."""
    old = _seen("a", _DIGEST, _H - 27 * 24 * HOUR_SECONDS, _H - 25 * 24 * HOUR_SECONDS)
    new = _seen("b", _DIGEST, _H, derived=True)

    scan = scan_keys((old, new), (FleetKey("a", _DIGEST),), start=_START)

    assert [(f.kind.value, f.severity.value, f.unheard, f.late) for f in scan.findings] == [
        ("our-key-elsewhere", "critical", False, True)
    ]
    assert scan.fleet_critical


@pytest.mark.parametrize(
    ("gap", "kind", "late"),
    [
        pytest.param(6 * 24 * HOUR_SECONDS, "migration", False, id="6-days"),
        pytest.param(MIGRATION_MAX_GAP_SECONDS, "migration", False, id="exactly-7-days"),
        pytest.param(MIGRATION_MAX_GAP_SECONDS + 1, "our-key-elsewhere", True, id="7-days-1-s"),
        pytest.param(25 * 24 * HOUR_SECONDS, "our-key-elsewhere", True, id="25-days"),
    ],
)
def test_our_derived_id_is_a_migration_at_most_seven_days_after_ours(
    gap: float, kind: str, late: bool
) -> None:
    """rs87 L1: the same gap as for an old id after the database followed."""
    mine = _seen_at("a", _H - 30 * 24 * HOUR_SECONDS, _H - 29 * 24 * HOUR_SECONDS)
    first = mine.last + gap
    new = KeySeen("b", _DIGEST, first, first + HOUR_SECONDS, (floor_hour(first),), derived=True)

    scan = scan_keys((mine, new), (FleetKey("a", _DIGEST),), start=_START)

    assert [(f.kind.value, f.late) for f in scan.findings] == [(kind, late)]


def test_our_derived_id_heard_after_our_node_is_not_late() -> None:
    mine = _seen("a", _DIGEST, _H - HOUR_SECONDS, _H)
    new = _seen("b", _DIGEST, _H, derived=True)

    scan = scan_keys((mine, new), (FleetKey("a", _DIGEST),), start=_START)

    assert [(f.kind.value, f.unheard, f.late) for f in scan.findings] == [
        ("our-key-elsewhere", False, False)
    ]


def test_our_key_late_on_its_derived_id_names_the_renumber_command() -> None:
    finding = KeyFinding(
        FindingKind.OUR_KEY_ELSEWHERE, Severity.CRITICAL, _DIGEST, ("a", "b"), True, late=True
    )

    assert render._finding_text(finding, {}) == (
        "a's database key is advertised by b, the id derived from it, first heard over a week "
        "after a was last heard: if a moved to firmware 2.8, run `mesh db renumber a`; "
        "otherwise it is a clone"
    )


@pytest.mark.parametrize("why", ["unheard", "late"])
def test_our_key_on_an_id_the_row_left_names_no_command(why: str) -> None:
    """r89-check C2: `mesh db renumber a` would take the row back to b."""
    finding = KeyFinding(
        FindingKind.OUR_KEY_ELSEWHERE,
        Severity.CRITICAL,
        _DIGEST,
        ("a", "b"),
        True,
        unheard=why == "unheard",
        late=why == "late",
    )

    assert render._finding_text(finding, {}, {("a", "b"): "2026-12-25"}) == (
        "a's database key was advertised by b, the id its row had until 2026-12-25, and not "
        "after that day: most likely the node itself before the move, otherwise a clone"
    )
    assert "mesh db renumber a" in render._finding_text(finding, {}, {("a", "c"): "2026-12-25"})


@pytest.mark.parametrize("days", [7, 30])
def test_a_migration_older_than_the_window_is_judged_on_every_stored_sighting(days: int) -> None:
    old = _seen("a", _DIGEST, _H - 10 * 24 * HOUR_SECONDS)
    new = _seen("b", _DIGEST, _H - 9 * 24 * HOUR_SECONDS, _H, derived=True)

    scan = scan_keys((old, new), (FleetKey("a", _DIGEST),), start=NOW - days * 24 * 3600)

    assert [(f.kind.value, f.severity.value) for f in scan.findings] == [("migration", "info")]
    assert not scan.fleet_critical


def _renumbered() -> tuple[str, KeySeen, KeySeen]:
    """Our 2.7 id's sightings, then our derived 2.8 id's, as after ``mesh db renumber``."""
    new_id = key_derived_id(_KEY).hex
    old = KeySeen(
        "a", _DIGEST, _H - 20 * HOUR_SECONDS, _H - 15 * HOUR_SECONDS, (_H - 20 * HOUR_SECONDS,)
    )
    new = KeySeen(new_id, _DIGEST, _H - 14 * HOUR_SECONDS, _H, (_H,), derived=True)
    return new_id, old, new


def test_our_old_id_after_the_database_followed_the_renumber_is_a_migration() -> None:
    new_id, old, new = _renumbered()

    scan = scan_keys((old, new), (fleet_key(new_id, _KEY),), start=_START)

    assert [(f.kind, f.severity, f.nodes) for f in scan.findings] == [
        (FindingKind.MIGRATION, Severity.INFO, ("a", new_id))
    ]
    assert not scan.fleet_critical


def test_our_old_id_heard_after_our_derived_id_started_is_still_critical() -> None:
    new_id, old, new = _renumbered()
    late = KeySeen("a", _DIGEST, old.first, _H - 10 * HOUR_SECONDS, old.hours)

    scan = scan_keys((late, new), (fleet_key(new_id, _KEY),), start=_START)

    assert [(f.kind, f.severity) for f in scan.findings] == [
        (FindingKind.OUR_KEY_ELSEWHERE, Severity.CRITICAL)
    ]


def test_a_clone_heard_only_long_before_our_derived_id_stays_critical() -> None:
    new_id, _, new = _renumbered()
    long_before = KeySeen(
        "a",
        _DIGEST,
        new.first - 9 * 24 * HOUR_SECONDS,
        new.first - 8 * 24 * HOUR_SECONDS,
        (floor_hour(new.first - 8 * 24 * HOUR_SECONDS),),
    )

    scan = scan_keys((long_before, new), (fleet_key(new_id, _KEY),), start=_START)

    assert [(f.kind, f.severity) for f in scan.findings] == [
        (FindingKind.OUR_KEY_ELSEWHERE, Severity.CRITICAL)
    ]


def _seen_at(node: str, first: float, last: float, digest: str = _DIGEST) -> KeySeen:
    return KeySeen(node, digest, first, last, (floor_hour(last),), derived=False)


def _pair(scan_findings: tuple[KeyFinding, ...], other: str) -> list[tuple[str, str]]:
    """The finding about our key on ``other``, as (kind, severity)."""
    return [(f.kind.value, f.severity.value) for f in scan_findings if other in f.nodes]


def test_our_key_on_an_old_id_is_no_migration_when_our_id_is_not_key_derived() -> None:
    """rs67 T2: only a move to the key-derived id is a migration; this is a clone."""
    ours = "0000beef"
    assert key_derived_id(_KEY).hex != ours
    mine = _seen_at(ours, _H - 14 * HOUR_SECONDS, _H)
    stranger = _seen_at("a", _H - 30 * HOUR_SECONDS, _H - 24 * HOUR_SECONDS)

    scan = scan_keys((stranger, mine), (fleet_key(ours, _KEY),), start=_START)

    assert _pair(scan.findings, "a") == [("our-key-elsewhere", "critical")]
    assert scan.fleet_critical


def test_a_migration_is_judged_on_the_derived_ids_whole_history_not_the_window() -> None:
    """rs69 T2: clipped to the window, the derived id would seem to start after ours ended."""
    day = 24 * HOUR_SECONDS
    t0 = _H - 21 * day
    ours = "aaaa0001"
    derived_id = key_derived_id(_KEY).hex
    assert derived_id != ours
    mine = KeySeen(ours, _DIGEST, t0 + 1 * day, t0 + 5 * day, (floor_hour(t0 + 5 * day),))
    clone = KeySeen(
        derived_id,
        _DIGEST,
        t0 + 2 * day,
        t0 + 20 * day,
        (floor_hour(t0 + 2 * day), floor_hour(t0 + 20 * day)),
        derived=True,
    )

    scan = scan_keys((mine, clone), (fleet_key(ours, _KEY),), start=t0 + 10 * day)

    assert _pair(scan.findings, derived_id) == [("our-key-elsewhere", "critical")]
    assert scan.fleet_critical


@pytest.mark.parametrize(
    ("gap", "kind"),
    [
        pytest.param(MIGRATION_MAX_GAP_SECONDS, "migration", id="exactly-7-days"),
        pytest.param(MIGRATION_MAX_GAP_SECONDS + 1, "our-key-elsewhere", id="7-days-and-1-s"),
        pytest.param(0, "our-key-elsewhere", id="no-gap"),
    ],
)
def test_the_migration_gap_ends_at_exactly_seven_days(gap: float, kind: str) -> None:
    """rs67 T11: the old id must go quiet before ours is first heard, at most 7 d before."""
    new_id, _, new = _renumbered()
    old = _seen_at("a", new.first - gap - HOUR_SECONDS, new.first - gap)

    scan = scan_keys((old, new), (fleet_key(new_id, _KEY),), start=_START)

    assert [k for k, _ in _pair(scan.findings, "a")] == [kind]


def test_the_migration_gap_runs_from_our_first_sighting_under_any_key() -> None:
    """rs67 T11: our node heard twice (an older key too): the earliest sighting counts."""
    new_id, _, new = _renumbered()
    older_key = fingerprint(hashlib.sha256(b"older").digest(), chars=16)
    earlier = KeySeen(new_id, older_key, new.first - 9 * 24 * HOUR_SECONDS, new.first - 1, ())
    old = _seen_at("a", earlier.first - 2 * HOUR_SECONDS, earlier.first - HOUR_SECONDS)

    scan = scan_keys((old, earlier, new), (fleet_key(new_id, _KEY),), start=_START)

    assert _pair(scan.findings, "a") == [("migration", "info")]


def test_another_of_our_nodes_holding_our_key_is_no_migration() -> None:
    new_id, old, new = _renumbered()

    scan = scan_keys((old, new), (fleet_key(new_id, _KEY), FleetKey("a")), start=_START)

    assert (FindingKind.MIGRATION, Severity.INFO) not in [
        (f.kind, f.severity) for f in scan.findings
    ]
    assert scan.fleet_critical


def test_our_key_on_its_derived_id_while_our_node_is_still_heard_is_critical() -> None:
    old = _seen("a", _DIGEST, _H)
    new = _seen("b", _DIGEST, _H, derived=True)

    assert _kinds(old, new, fleet=(FleetKey("a", _DIGEST),)) == [
        ("our-key-elsewhere", "critical", ("a", "b"), True)
    ]


@pytest.mark.parametrize(("derived", "severity"), [(True, "critical"), (False, "warning")])
def test_our_id_with_another_key(derived: bool, severity: str) -> None:
    found = _kinds(_seen("a", "sha256:" + "2" * 16), fleet=(FleetKey("a", _DIGEST, derived),))

    assert found == [("our-id-other-key", severity, ("a",), True)]


@pytest.mark.parametrize(
    ("severity", "says"),
    [
        (Severity.CRITICAL, "its id derives from the database key, so this is another device"),
        (
            Severity.WARNING,
            "the database is out of date, the node was re-flashed, or it is a spoof",
        ),
    ],
)
def test_our_id_with_another_key_says_why_it_is_critical(severity: Severity, says: str) -> None:
    finding = KeyFinding(FindingKind.OUR_ID_OTHER_KEY, severity, _DIGEST, ("a",), True)

    assert says in render._finding_text(finding, {})


def test_a_weak_key_has_the_audits_severity_and_checks() -> None:
    audit = KeyAudit(Severity.WARNING, ("monotonic",))
    entry = KeySeen("a", _DIGEST, NOW, NOW, (_H,), audit=audit)

    scan = scan_keys((entry,), (FleetKey("a"),), start=_START)

    assert scan.findings == (
        KeyFinding(FindingKind.WEAK_KEY, Severity.WARNING, _DIGEST, ("a",), True, ("monotonic",)),
    )
    assert not scan.fleet_critical


@pytest.mark.parametrize(
    ("old_derived", "new_derived", "severity"),
    [(False, False, "warning"), (True, False, "critical"), (True, True, "warning")],
)
def test_a_changed_key(old_derived: bool, new_derived: bool, severity: str) -> None:
    old = _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS, derived=old_derived)
    new = _seen("a", "sha256:" + "3" * 16, _H, derived=new_derived)

    assert _kinds(old, new) == [("key-changed", severity, ("a",), False)]


def test_a_changed_key_of_ours_with_a_database_key_is_left_to_the_database_check() -> None:
    old = _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS)
    new = _seen("a", "sha256:" + "3" * 16, _H)

    assert _kinds(old, new, fleet=(FleetKey("a", _DIGEST),)) == [
        ("our-id-other-key", "warning", ("a",), True)
    ]
    assert _kinds(old, new, fleet=(FleetKey("a"),)) == [("key-changed", "warning", ("a",), True)]


def test_sightings_and_hours_before_the_window_are_left_out() -> None:
    old = _seen("a", _DIGEST, _H - 40 * 24 * HOUR_SECONDS)
    straddling = _seen("b", _DIGEST, _H - 40 * 24 * HOUR_SECONDS, _H)
    alternating = _seen("c", _DIGEST, _H - 2 * HOUR_SECONDS)

    scan = scan_keys((old, straddling, alternating), (), start=NOW - 10 * 24 * 3600)

    assert [entry.node for entry in scan.seen] == ["b", "c"]
    assert scan.seen[0].hours == (_H,)
    assert scan.seen[0].first == NOW - 10 * 24 * 3600
    assert scan.findings[0].kind is FindingKind.HANDOVER


def test_findings_are_sorted_most_serious_first_and_counted() -> None:
    audit = KeyAudit(Severity.WARNING, ("monotonic",))
    seen = (
        _seen("a", _DIGEST, _H),
        _seen("b", _DIGEST, _H),
        KeySeen("c", "sha256:" + "4" * 16, NOW, NOW, (_H,), audit=audit),
        _seen("d", "sha256:" + "5" * 16, derived=True),
    )

    scan = scan_keys(seen, (FleetKey("a"),), start=_START)

    assert [f.kind for f in scan.findings] == [FindingKind.CLONE, FindingKind.WEAK_KEY]
    assert (scan.nodes, scan.fleet_seen, scan.derived) == (4, ("a",), ("d",))


def test_our_key_on_its_derived_id_heard_the_moment_ours_stopped_is_critical() -> None:
    old = KeySeen("a", _DIGEST, _H - 7200.0, _H + 50.0, (_H - 7200,))
    new = KeySeen("b", _DIGEST, _H + 50.0, _H + 60.0, (_H,), derived=True)

    assert _kinds(old, new, fleet=(FleetKey("a", _DIGEST),))[0][:2] == (
        "our-key-elsewhere",
        "critical",
    )


def test_a_critical_finding_about_outsiders_only_is_no_fleet_failure() -> None:
    scan = scan_keys((_seen("a"), _seen("b")), (FleetKey("c"),), start=_START)

    assert scan.findings[0].severity is Severity.CRITICAL
    assert not scan.fleet_critical


def test_severity_ranks_before_the_kind() -> None:
    audit = KeyAudit(Severity.CRITICAL, ("blocklist",))
    handover = (_seen("a", _DIGEST, _H - 3 * HOUR_SECONDS), _seen("b", _DIGEST, _H))
    weak = KeySeen("c", "sha256:" + "6" * 16, NOW, NOW, (_H,), audit=audit)

    scan = scan_keys((*handover, weak), (), start=_START)

    assert [f.kind for f in scan.findings] == [FindingKind.WEAK_KEY, FindingKind.HANDOVER]


def _at(node: str, first: float, last: float, *, derived: bool = False) -> KeySeen:
    hours = tuple(sorted({floor_hour(first), floor_hour(last)}))
    return KeySeen(node, _DIGEST, first, last, hours, derived=derived)


def test_a_hand_over_inside_one_hour_is_no_clone() -> None:
    old = _at("a", _H - 7200 + 60, _H + 5 * 60)
    new = _at("b", _H + 40 * 60, _H + 50 * 60, derived=True)

    scan = scan_keys((old, new), (FleetKey("a"),), start=_START)

    assert [(f.kind, f.severity) for f in scan.findings] == [(FindingKind.MIGRATION, Severity.INFO)]
    assert not scan.fleet_critical
    assert _kinds(old, _at("b", _H + 40 * 60, _H + 50 * 60))[0][0] == "handover"


def test_overlapping_sightings_in_a_common_hour_stay_a_clone() -> None:
    a = _at("a", _H + 60, _H + 50 * 60)
    b = _at("b", _H + 40 * 60, _H + 55 * 60, derived=True)

    assert _kinds(a, b)[0][:2] == ("clone", "critical")


def test_alternation_follows_the_first_sighting_order_within_an_hour() -> None:
    a = KeySeen("a", _DIGEST, _H + 60, _H + 120, (_H - HOUR_SECONDS, _H))
    b = KeySeen("b", _DIGEST, _H + 600, _H + 900, (_H, _H + HOUR_SECONDS))

    assert _kinds(a, b)[0][0] == "handover"


def test_an_old_key_heard_before_our_database_key_is_a_rekey_not_a_finding() -> None:
    old = _at("a", _H - 5 * HOUR_SECONDS, _H - 4 * HOUR_SECONDS)
    old = KeySeen("a", "sha256:" + "7" * 16, old.first, old.last, old.hours)
    current = _at("a", _H - 3 * HOUR_SECONDS, _H)
    late = KeySeen(
        "a",
        "sha256:" + "8" * 16,
        _H - 2 * HOUR_SECONDS,
        _H - 2 * HOUR_SECONDS + 60,
        (_H - 2 * HOUR_SECONDS,),
    )

    fleet = (FleetKey("a", _DIGEST),)

    assert _kinds(old, current, fleet=fleet) == []
    assert _kinds(old, current, late, fleet=fleet) == [
        ("our-id-other-key", "warning", ("a",), True)
    ]


def test_sightings_touching_at_one_instant_are_at_the_same_time() -> None:
    a = _at("a", _H + 60, _H + 600)
    b = _at("b", _H + 600, _H + 900)

    assert _kinds(a, b)[0][:2] == ("clone", "critical")
    assert _kinds(_at("a", _H + 600, _H + 900), _at("b", _H + 60, _H + 600))[0][0] == "clone"


def test_an_other_key_heard_until_the_database_key_appears_is_still_reported() -> None:
    current = _at("a", _H - 3 * HOUR_SECONDS, _H)
    other = KeySeen(
        "a", "sha256:" + "7" * 16, current.first - 600, current.first, current.hours[:1]
    )

    assert _kinds(other, current, fleet=(FleetKey("a", _DIGEST),)) == [
        ("our-id-other-key", "warning", ("a",), True)
    ]


def test_one_key_on_thirteen_outsider_ids_is_one_clone_of_all_of_them() -> None:
    seen = friend_sightings(_DIGEST)

    scan = scan_keys(seen, (), start=FRIEND_NOW - 30 * 24 * 3600)

    assert scan.findings == (
        KeyFinding(FindingKind.CLONE, Severity.CRITICAL, _DIGEST, FRIEND_IDS, fleet=False),
    )
    assert not scan.fleet_critical
    assert scan.nodes == 13


def test_thirteen_ids_with_one_of_our_database_keys_are_our_key_elsewhere() -> None:
    seen = friend_sightings(_DIGEST)

    scan = scan_keys(seen, (FleetKey("d0000a01", _DIGEST),), start=FRIEND_NOW - 30 * 24 * 3600)

    assert [(f.kind, f.severity, f.nodes) for f in scan.findings] == [
        (FindingKind.OUR_KEY_ELSEWHERE, Severity.CRITICAL, ("d0000a01", node))
        for node in FRIEND_IDS
    ]
    assert scan.fleet_critical


def test_heard_together_is_the_scans_clone_rule() -> None:
    same_hour = (_seen("a", _DIGEST, _H), _seen("b", _DIGEST, _H))
    alternating = (
        _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS, _H - HOUR_SECONDS),
        _seen("b", _DIGEST, _H - 2 * HOUR_SECONDS),
    )
    one_after_another = (
        _seen("a", _DIGEST, _H - 3 * HOUR_SECONDS, _H - 2 * HOUR_SECONDS),
        _seen("b", _DIGEST, _H - HOUR_SECONDS, _H),
    )

    assert heard_together(same_hour)
    assert heard_together(alternating)
    assert not heard_together(one_after_another)
    assert not heard_together((_seen("a"),))
    assert not heard_together(())


def _hourly(node: str, start: int, count: int) -> KeySeen:
    """A sighting heard every hour, ``count`` times from ``start``, merged as stored."""
    seen = _seen(node, _DIGEST, start)
    for step in range(1, count):
        seen = merge_seen(seen, _seen(node, _DIGEST, start + step * HOUR_SECONDS))
    return seen


@pytest.mark.parametrize("days", [4, 20])
def test_a_clone_stays_one_once_the_originals_oldest_hours_are_dropped(days: int) -> None:
    """A heard hourly throughout, B on days 1 to 3 only (rs89 L1)."""
    began = _H - 20 * 24 * HOUR_SECONDS
    original = _hourly("a", began, days * 24)
    copy = _hourly("b", began + 24 * HOUR_SECONDS, 48)

    scan = scan_keys((original, copy), (FleetKey("a"),), start=_START)

    assert (min(original.hours) > copy.last) is (days == 20)
    assert [(f.kind, f.severity) for f in scan.findings] == [(FindingKind.CLONE, Severity.CRITICAL)]
    assert scan.fleet_critical
    assert heard_together((copy, original))


def test_a_clone_stays_one_when_the_window_clips_both_first_sightings() -> None:
    began = _H - 31 * 24 * HOUR_SECONDS
    original = _hourly("a", began, 31 * 24)
    copy = _hourly("b", began + 12 * HOUR_SECONDS, 48)

    scan = scan_keys((original, copy), (), start=_START)

    assert [f.kind for f in scan.findings] == [FindingKind.CLONE]


def test_a_hand_over_to_an_id_with_dropped_hours_stays_one() -> None:
    """The new id is heard for weeks, but never before the old one went quiet."""
    began = _H - 20 * 24 * HOUR_SECONDS
    old = _hourly("a", began, 48)
    new = _hourly("b", began + 48 * HOUR_SECONDS, 18 * 24)

    scan = scan_keys((old, new), (), start=_START)

    assert len(new.hours) == MAX_KEY_HOURS
    assert [f.kind for f in scan.findings] == [FindingKind.HANDOVER]


def test_the_span_alone_is_no_alternation_while_every_hour_is_kept() -> None:
    """One hour short of the cap, the hours themselves decide."""
    outer = KeySeen(
        "a",
        _DIGEST,
        _H - 500 * HOUR_SECONDS,
        _H + 20,
        tuple(_H - n * HOUR_SECONDS for n in reversed(range(MAX_KEY_HOURS - 1))),
    )
    inner = _seen("b", _DIGEST, _H - 400 * HOUR_SECONDS)

    assert not heard_together((outer, inner))


def test_coverage_counts_listed_nodes_that_advertised_a_key() -> None:
    scan = scan_keys((_seen("a"), _seen("b", "sha256:" + "1" * 16)), (), start=_START)

    assert coverage(scan, {"a", "c", "d"}) == KeyCoverage(with_key=2, listed=3, listed_visible=1)


def test_coverage_never_shows_more_visible_than_listed() -> None:
    scan = scan_keys(tuple(_seen(n, "sha256:" + n * 16) for n in "abcd"), (), start=_START)

    found = coverage(scan, {"a"})

    assert found == KeyCoverage(with_key=4, listed=1, listed_visible=1)


def test_coverage_without_a_node_list() -> None:
    scan = scan_keys((_seen("a"),), (), start=_START)

    assert coverage(scan, None) == KeyCoverage(with_key=1, listed=None, listed_visible=None)


_DAY: Final = 24 * HOUR_SECONDS
_ANOTHER: Final = "sha256:" + "9" * 16


def test_our_node_heard_long_before_and_after_its_derived_id_is_not_late() -> None:
    """rs88 S1: our node's latest sighting dates the silence, not its earliest."""
    new = _seen_at("b", _H - 5 * _DAY, _H)
    new = KeySeen("b", _DIGEST, new.first, new.last, new.hours, derived=True)
    long_before = _seen_at("a", _H - 15 * _DAY, _H - 14 * _DAY, digest=_ANOTHER)
    after = _seen_at("a", _H - 2 * _DAY, _H - _DAY)

    scan = scan_keys((long_before, after, new), (FleetKey("a", _DIGEST),), start=_START)

    assert [(f.kind, f.unheard, f.late) for f in scan.findings] == [
        (FindingKind.OUR_KEY_ELSEWHERE, False, False)
    ]


def test_a_short_window_does_not_make_our_key_on_its_derived_id_late() -> None:
    """rs88 S2: judged on the stored sightings, not the window's clipped first sighting."""
    new = KeySeen("b", _DIGEST, _H - 30 * _DAY, _H, (_H - 30 * _DAY, _H), derived=True)
    mine = _seen_at("a", _H - 31 * _DAY, _H - 29 * _DAY)

    scan = scan_keys((mine, new), (FleetKey("a", _DIGEST),), start=NOW - 7 * _DAY)

    assert [(f.kind, f.unheard, f.late) for f in scan.findings] == [
        (FindingKind.OUR_KEY_ELSEWHERE, False, False)
    ]


def test_our_node_heard_only_before_the_window_is_late_not_unheard() -> None:
    """rs88 S3: a stored sighting outside ``--days`` still counts as our node heard."""
    mine = _seen_at("a", _H - 29 * _DAY, _H - 28 * _DAY)
    new = KeySeen("b", _DIGEST, _H - 2 * _DAY, _H, (_H,), derived=True)

    scan = scan_keys((mine, new), (FleetKey("a", _DIGEST),), start=NOW - 7 * _DAY)

    assert "a" not in scan.fleet_seen
    assert [(f.kind, f.unheard, f.late) for f in scan.findings] == [
        (FindingKind.OUR_KEY_ELSEWHERE, False, True)
    ]


def test_our_derived_row_never_heard_with_its_key_on_another_id_is_critical() -> None:
    """rs88 S4: no sighting of ours to date a move from: critical, and no crash."""
    ours = key_derived_id(_KEY).hex
    other = _seen_at("a", _H - 2 * _DAY, _H - _DAY)

    scan = scan_keys((other,), (fleet_key(ours, _KEY),), start=_START)

    assert [(f.kind, f.severity, f.nodes) for f in scan.findings] == [
        (FindingKind.OUR_KEY_ELSEWHERE, Severity.CRITICAL, (ours, "a"))
    ]


@pytest.mark.parametrize(("other_last", "found"), [(50.0, True), (5.0, False)])
def test_another_key_is_old_only_when_heard_before_our_key_first_was(
    other_last: float, found: bool
) -> None:
    """rs88 S5: our key first heard at 10 s (and again from 100 s): the earliest sighting counts."""
    base = _H - 3 * HOUR_SECONDS
    ours = (
        KeySeen("a", _DIGEST, base + 10, base + 20, (floor_hour(base),)),
        KeySeen("a", _DIGEST, base + 100, base + 200, (floor_hour(base),)),
    )
    other = KeySeen("a", _ANOTHER, base, base + other_last, (floor_hour(base),))

    scan = scan_keys((*ours, other), (FleetKey("a", _DIGEST),), start=_START)

    assert [f.kind for f in scan.findings] == ([FindingKind.OUR_ID_OTHER_KEY] if found else [])

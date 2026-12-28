"""Text and JSON of the pre-flight mesh key check and of health's fleet key summary."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re

import pytest

from meshprovision.crypto.redact import fingerprint
from meshprovision.health.history import DAY_SECONDS, HOUR_SECONDS
from meshprovision.network.freshness import RegionAge
from meshprovision.network.keycheck import (
    FleetKeySummary,
    KeyMove,
    MeshKeyCheck,
    MeshVerdict,
    check_device_key,
)
from meshprovision.network.keys import FindingKind, KeyFinding, Severity
from meshprovision.network.render_common import time_text
from meshprovision.network.render_keycheck import (
    COVERAGE_CAVEAT,
    fleet_summary_json,
    fleet_summary_line,
    move_json,
    preflight_json,
    stale_note,
    verdict_text,
)
from tests.unit.network_fixtures import FRIEND_IDS, FRIEND_NOW, friend_sightings

pytestmark = pytest.mark.unit

_KEY = hashlib.sha256(b"device").digest()
_DIGEST = fingerprint(_KEY, chars=16)
_SHORT = fingerprint(_KEY)
_NOW = FRIEND_NOW
_PL = (RegionAge("PL", _NOW - 2 * DAY_SECONDS, stale=False),)


def _check(verdict: MeshVerdict, severity: Severity | None, *others: str) -> MeshKeyCheck:
    return MeshKeyCheck(
        verdict=verdict,
        severity=severity,
        digest=_DIGEST,
        others=others,
        fleet_others=(),
        first=_NOW - 5 * DAY_SECONDS if others else None,
        last=_NOW - 4 * DAY_SECONDS if others else None,
        regions=("PL",) if others else (),
        ages=_PL,
    )


def _friend() -> MeshKeyCheck:
    return check_device_key(
        {"PL": friend_sightings(_DIGEST)},
        node="d0000a01",
        digest=_DIGEST,
        derived=False,
        fleet=(),
        ages=_PL,
        now=_NOW,
    )


def _hexes(text: str) -> set[int]:
    return {len(match) for match in re.findall(r"sha256:([0-9a-f]+)", text)}


def test_no_data_says_the_key_was_not_checked() -> None:
    text = verdict_text(_check(MeshVerdict.NO_DATA, None), now=_NOW)

    assert "NOT checked" in text
    assert "`mesh network keys`" in text


def test_not_seen_carries_the_coverage_caveat_and_the_data_age() -> None:
    text = verdict_text(_check(MeshVerdict.NOT_SEEN, None), now=_NOW)

    assert f"{_SHORT} is advertised by no other id in PL" in text
    assert "2 days old" in text
    assert COVERAGE_CAVEAT in text


def test_a_clone_names_three_ids_and_counts_the_rest() -> None:
    text = verdict_text(_friend(), now=_NOW)

    assert "13 other id(s)" in text
    assert f"{FRIEND_IDS[0]}, {FRIEND_IDS[1]}, {FRIEND_IDS[2]} and 10 more" in text
    assert "CVE-2025-52464" in text
    assert "replay" in text
    assert "`mesh network keys`" in text


@pytest.mark.parametrize(
    ("verdict", "severity", "says"),
    [
        (MeshVerdict.MIGRATION, Severity.INFO, "firmware 2.8"),
        (MeshVerdict.HANDOVER, Severity.WARNING, "never at the same time"),
        (MeshVerdict.AMBIGUOUS, Severity.WARNING, "before its firmware 2.8 upgrade"),
    ],
)
def test_the_other_verdicts_name_the_id_and_say_what_it_may_be(
    verdict: MeshVerdict, severity: Severity, says: str
) -> None:
    text = verdict_text(_check(verdict, severity, "b0000001"), now=_NOW)

    assert "b0000001" in text
    assert says in text
    assert _hexes(text) == {8}


def test_fleet_ids_holding_the_key_are_named_for_the_database_checks() -> None:
    check = MeshKeyCheck(
        MeshVerdict.NOT_SEEN, None, _DIGEST, (), ("d00000bc",), None, None, (), _PL
    )

    assert "d00000bc" in verdict_text(check, now=_NOW)


def test_remote_ids_are_made_terminal_safe() -> None:
    text = verdict_text(_check(MeshVerdict.HANDOVER, Severity.WARNING, "b\x1b[31m1"), now=_NOW)

    assert "\x1b" not in text


def test_preflight_json_holds_the_sixteen_digit_digest_only() -> None:
    document = preflight_json(_friend(), ("a note",))

    assert document == {
        "verdict": "clone",
        "severity": "critical",
        "key": _DIGEST,
        "others": list(FRIEND_IDS),
        "fleet_others": [],
        "first_heard": document["first_heard"],
        "last_heard": "2026-12-10T12:12:20Z",
        "regions": ["PL"],
        "data_as_of": {"PL": "2026-12-08T21:00:00Z"},
        "stale_regions": [],
        "notes": ["a note"],
    }
    assert document["first_heard"] == "2026-11-20T12:00:10Z"
    assert _hexes(json.dumps(document)) == {16}


def test_preflight_json_lists_stale_and_never_fetched_regions() -> None:
    ages = (RegionAge("PL", None, stale=True), RegionAge("DE", _NOW, stale=False))
    check = MeshKeyCheck(MeshVerdict.NO_DATA, None, _DIGEST, (), (), None, None, (), ages)

    document = preflight_json(check, ())

    assert document["data_as_of"] == {"PL": None, "DE": "2026-12-10T21:00:00Z"}
    assert document["stale_regions"] == ["PL"]
    assert document["severity"] is None


@pytest.mark.parametrize(
    ("fetched_at", "why", "text"),
    [
        (
            _NOW - 9 * DAY_SECONDS - 5,
            "fetch failed",
            "PL key data is 9 days old (fetch failed); a clone heard since then is not seen",
        ),
        (
            None,
            "--no-fetch",
            "PL key data is never fetched (--no-fetch); a clone heard since then is not seen",
        ),
    ],
)
def test_stale_note(fetched_at: float | None, why: str, text: str) -> None:
    assert stale_note("PL", fetched_at, why, now=_NOW) == text


def test_a_stale_note_makes_the_region_and_the_reason_terminal_safe() -> None:
    assert "\x1b" not in stale_note("P\x1bL", None, "why", now=_NOW)
    assert "\x1b" not in stale_note("PL", None, "w\x1b[2Jhy", now=_NOW)


def _summary(critical: int = 1, *, checked: bool = True) -> FleetKeySummary:
    finding = KeyFinding(
        FindingKind.OUR_KEY_ELSEWHERE,
        Severity.CRITICAL,
        _DIGEST,
        ("d0000a01", "b0000001"),
        fleet=True,
    )
    return FleetKeySummary(
        our_key_elsewhere=1 if checked else 0,
        clones_with_ours=0,
        other_key_on_ours=0,
        critical=critical,
        findings=(finding,) if checked else (),
        ages=_PL,
        checked=checked,
    )


def test_the_fleet_summary_line_counts_and_ages() -> None:
    line = fleet_summary_line(_summary(), now=_NOW)

    assert line.plain == (
        "Keys: 1 of our keys advertised by another id, 0 clone(s) with our nodes, "
        "0 of our ids with another key (1 critical); PL data 2 days old. "
        "See `mesh network keys`."
    )
    assert "red" in str(line.style)


def test_a_clean_fleet_summary_line_is_not_red() -> None:
    assert "red" not in str(fleet_summary_line(_summary(critical=0), now=_NOW).style)


def test_the_fleet_summary_without_data_says_not_checked() -> None:
    line = fleet_summary_line(_summary(0, checked=False), now=_NOW)

    assert line.plain == "Keys: not checked (no stored key data). See `mesh network keys`."


def test_the_fleet_summary_json() -> None:
    document = fleet_summary_json(_summary(), ("a note",))

    assert document == {
        "checked": True,
        "our_key_elsewhere": 1,
        "clones_with_ours": 0,
        "other_key_on_ours": 0,
        "critical": 1,
        "findings": [
            {
                "kind": "our-key-elsewhere",
                "severity": "critical",
                "key": _DIGEST,
                "nodes": ["d0000a01", "b0000001"],
            }
        ],
        "data_as_of": {"PL": "2026-12-08T21:00:00Z"},
        "stale_regions": [],
        "note": COVERAGE_CAVEAT,
        "notes": ["a note"],
        "renumber": [],
    }


def test_the_fleet_summary_json_names_each_move_with_its_short_name() -> None:
    move = KeyMove("cf1a2b18", "081a2b05", True, _NOW, ("PL",))
    summary = dataclasses.replace(_summary(), moves=(move,))

    named = fleet_summary_json(summary, (), {"cf1a2b18": "Nod4"})["renumber"]
    unnamed = fleet_summary_json(summary, ())["renumber"]

    assert named == [move_json(move, "Nod4")]
    assert unnamed == [move_json(move, None)]


def test_a_fleet_summary_line_with_an_hour_old_region() -> None:
    summary = FleetKeySummary(0, 0, 0, 0, (), (RegionAge("PL", _NOW - HOUR_SECONDS, False),), True)

    assert "PL data 1 h old" in fleet_summary_line(summary, now=_NOW).plain


# Round 84 pins (T18-T24): each kills a surviving mutant of render_keycheck.


def test_exactly_three_other_ids_are_named_without_a_count() -> None:
    text = verdict_text(_check(MeshVerdict.CLONE, Severity.CRITICAL, *FRIEND_IDS[:3]), now=_NOW)

    assert f"{FRIEND_IDS[0]}, {FRIEND_IDS[1]}, {FRIEND_IDS[2]} (first" in text
    assert "more" not in text


def test_a_fourth_other_id_is_counted() -> None:
    """rs89 T9: one id more than named must not vanish."""
    text = verdict_text(_check(MeshVerdict.CLONE, Severity.CRITICAL, *FRIEND_IDS[:4]), now=_NOW)

    assert f"{FRIEND_IDS[2]} and 1 more (first" in text


def test_not_seen_without_any_region_says_no_region() -> None:
    check = MeshKeyCheck(MeshVerdict.NOT_SEEN, None, _DIGEST, (), (), None, None, (), ())

    assert f"{_SHORT} is advertised by no other id in no region (). " in verdict_text(
        check, now=_NOW
    )


_FIRST = _NOW - 5 * DAY_SECONDS
_LAST = _NOW - 4 * DAY_SECONDS


@pytest.mark.parametrize(
    ("verdict", "severity", "says"),
    [
        (
            MeshVerdict.CLONE,
            Severity.CRITICAL,
            f"(first {time_text(_FIRST)}, last {time_text(_LAST)})",
        ),
        (MeshVerdict.MIGRATION, Severity.INFO, f"b0000001 until {time_text(_LAST)}, before"),
        (MeshVerdict.AMBIGUOUS, Severity.WARNING, f"(still heard, last {time_text(_LAST)})"),
        (MeshVerdict.HANDOVER, Severity.WARNING, f"b0000001, last heard {time_text(_LAST)}, never"),
    ],
)
def test_each_verdict_puts_first_and_last_heard_in_their_place(
    verdict: MeshVerdict, severity: Severity, says: str
) -> None:
    assert time_text(_FIRST) != time_text(_LAST)

    assert says in verdict_text(_check(verdict, severity, "b0000001"), now=_NOW)


def test_a_checked_fleet_summary_without_regions_has_no_trailing_separator() -> None:
    summary = FleetKeySummary(0, 0, 0, 0, (), (), True)

    assert fleet_summary_line(summary, now=_NOW).plain == (
        "Keys: 0 of our keys advertised by another id, 0 clone(s) with our nodes, "
        "0 of our ids with another key (0 critical). See `mesh network keys`."
    )


def test_each_fleet_summary_count_is_in_its_place() -> None:
    summary = FleetKeySummary(1, 2, 3, 4, (), _PL, True)

    assert fleet_summary_line(summary, now=_NOW).plain == (
        "Keys: 1 of our keys advertised by another id, 2 clone(s) with our nodes, "
        "3 of our ids with another key (4 critical); PL data 2 days old. "
        "See `mesh network keys`."
    )


def test_preflight_json_lists_the_fleet_ids_holding_the_key() -> None:
    check = MeshKeyCheck(
        MeshVerdict.NOT_SEEN, None, _DIGEST, (), ("d00000bc", "d0000a01"), None, None, (), _PL
    )

    assert preflight_json(check, ())["fleet_others"] == ["d00000bc", "d0000a01"]


_HOSTILE = "P\x1b[31mL"


def test_a_hostile_region_name_is_terminal_safe_in_every_output() -> None:
    ages = (RegionAge(_HOSTILE, _NOW - 9 * DAY_SECONDS, stale=True),)
    check = MeshKeyCheck(MeshVerdict.NOT_SEEN, None, _DIGEST, (), (), None, None, (), ages)
    summary = FleetKeySummary(0, 0, 0, 0, (), ages, True)

    documents = (preflight_json(check, ()), fleet_summary_json(summary, ()))
    texts = [
        verdict_text(check, now=_NOW),
        fleet_summary_line(summary, now=_NOW).plain,
        stale_note(_HOSTILE, None, "why", now=_NOW),
        *(region for document in documents for region in _regions_in(document)),
    ]

    assert len(texts) == 7
    for text in texts:
        assert "\x1b" not in text


def _regions_in(document: dict[str, object]) -> list[str]:
    """The region names a JSON document carries (json.dumps would escape an ESC itself)."""
    data_as_of = document["data_as_of"]
    stale = document["stale_regions"]
    assert isinstance(data_as_of, dict)
    assert isinstance(stale, list)
    return [*data_as_of, *stale]

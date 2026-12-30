"""Which answers of a probe may be written to the row, by column, proof and guard."""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from meshprovision.coordinates import rounding_text, stated_bits
from meshprovision.db.nodes import NodeRecord
from meshprovision.learn.decide import PROOFS, RECORDABLE, Known, Skip
from meshprovision.learn.decide import Trust as Nearness
from meshprovision.nodeid import NodeId
from meshprovision.probe.collect import Outcome, ProbeReply, ProbeResult, Trust
from meshprovision.probe.messages import Facts, MetricFacts, PositionFacts, UserFacts
from meshprovision.probe.record import (
    WRITABLE,
    KeyDoubt,
    LeftOut,
    ProbeDecision,
    decide_probe,
    first_key,
    identity_doubt,
)
from meshprovision.remote.probe_plan import ProbeKind

pytestmark = pytest.mark.unit

_NODE, _GATEWAY = NodeId.from_hex("deadbe01"), NodeId.from_hex("deadbe0a")
_KEY, _OTHER = (hashlib.sha256(word).digest() for word in (b"one", b"two"))
_NOW = datetime(2026, 12, 30, 14, 0, tzinfo=UTC)
_AT = _NOW - timedelta(minutes=1)
_USER = {"short_name": "HILL", "long_name": "Hilltop", "hw_model": "RAK4631", "role": "ROUTER"}


def _rounded(degrees: float, bits: int) -> float:
    """Round as ``PositionModule`` does: clear the rest of the bits, and set the first of them."""
    number = round(degrees * 1e7) & (0xFFFFFFFF << (32 - bits))
    return round((number + (1 << (31 - bits))) / 1e7, 7)


def _place(
    latitude: float = 50.1234567,
    longitude: float = 20.1234567,
    *,
    altitude: int | None = 300,
    bits: int | None = 32,
    time: int | None = None,
) -> PositionFacts:
    if bits is not None and bits < 32:
        latitude, longitude = _rounded(latitude, bits), _rounded(longitude, bits)
    return PositionFacts(latitude, longitude, altitude, bits, time)


def _reply(kind: ProbeKind, facts: Facts, trust: Trust = Trust.CHANNEL) -> ProbeReply:
    return ProbeReply(kind, Outcome.ANSWERED, facts=facts, trust=trust, at=_AT.timestamp())


def _user(key: bytes = b"", trust: Trust = Trust.CHANNEL, **columns: str) -> ProbeReply:
    return _reply(ProbeKind.NODE_INFO, UserFacts(columns or _USER, key), trust)


def _result(*replies: ProbeReply, other_key: bytes = b"") -> ProbeResult:
    return ProbeResult(_NODE, _GATEWAY, replies, other_key=other_key)


def _row(**cells: Any) -> NodeRecord:
    return NodeRecord(node_id="deadbe01", **cells)


def _decide(
    row: NodeRecord,
    *replies: ProbeReply,
    asked: NodeRecord | None = None,
    known: Mapping[str, Sequence[Known]] | None = None,
    now: datetime = _NOW,
) -> ProbeDecision:
    cells = (asked or row).to_row()
    return decide_probe(row, _result(*replies), cells, now=now.timestamp(), known=known or {})


def _written(found: ProbeDecision) -> dict[str, str]:
    return {change.column: change.after for change in found.changes}


def _left(found: ProbeDecision) -> dict[str, str]:
    return {one.change.column: one.reason.value for one in found.left_out}


def _at(facts: PositionFacts) -> ProbeReply:
    return _reply(ProbeKind.POSITION, facts)


# --- what is written ---------------------------------------------------------------------


@pytest.mark.parametrize("trust", list(Trust))
def test_every_proof_writes_every_column_and_is_noted(trust: Trust) -> None:
    row = _row(long_name="Typed by hand", role="CLIENT")

    found = _decide(row, _user(trust=trust), _reply(ProbeKind.POSITION, _place(), trust))

    assert _written(found) == {
        **_USER,
        "gps_lat": "50.1234567",
        "gps_lon": "20.1234567",
        "gps_alt": "300",
    }
    assert found.left_out == ()
    assert {(fact.source, fact.at, fact.proof) for fact in found.facts.values()} == {
        ("probe", _AT, trust.value)
    }


def test_every_proof_has_its_words() -> None:
    assert set(PROOFS) == set(Trust)


def test_what_a_probe_may_never_write() -> None:
    names = {"short_name", "long_name", "role", "gps_lat", "gps_lon", "gps_alt"}
    assert names == WRITABLE - RECORDABLE
    assert set(_row().to_row()) >= WRITABLE


def test_a_column_out_of_the_list_is_never_written() -> None:
    assert _decide(_row(region="EU_868"), _user(region="US", notes="x")).changes == ()


def test_metrics_and_requests_without_an_answer_write_nothing() -> None:
    metrics = _reply(ProbeKind.TELEMETRY, MetricFacts(80, False, 4.0, None, None, None))
    silent = dataclasses.replace(_user(), outcome=Outcome.NO_ANSWER)
    assert _decide(_row(), metrics, silent) == ProbeDecision()


def test_a_row_that_agrees_changes_nothing() -> None:
    row = _row(**_USER, gps_lat=50.12346, gps_lon=20.12346, gps_alt=310)
    found = _decide(row, _user(), _at(_place()))
    assert (found.changes, found.left_out) == ((), ())


# --- names -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("column", "name", "is_taken"),
    [
        ("short_name", "HILL", True),
        ("short_name", "HILLS", False),
        ("short_name", "\N{MOUNTAIN}", True),
        ("short_name", "\N{SNOW CAPPED MOUNTAIN}", True),
        ("short_name", "\N{SNOW CAPPED MOUNTAIN}\N{SNOW CAPPED MOUNTAIN}", False),
        ("long_name", "a" * 24, True),
        ("long_name", "a" * 25, False),
        ("long_name", "\N{LATIN SMALL LETTER Z WITH DOT ABOVE}" * 12, True),
        ("long_name", "\N{LATIN SMALL LETTER Z WITH DOT ABOVE}" * 13, False),
        ("long_name", "=1+1", True),  # the sheet holds it as text, see the e2e test
        ("long_name", "two\nlines", False),
        ("long_name", "red\x1b[31m", False),
        ("long_name", "turned\N{RIGHT-TO-LEFT OVERRIDE}", False),
        ("long_name", "hid\N{ZERO WIDTH SPACE}den", False),
        ("long_name", "line\N{LINE SEPARATOR}two", False),
        ("long_name", "lone\ud800", False),
        ("long_name", "A\uffffB", False),
        ("long_name", "A\ufffeB", False),
        ("long_name", "A\U0010ffffB", False),
        ("long_name", "A\ufffdB", True),
        ("long_name", "\u200d", False),
        ("long_name", "Hill\u200dtop", False),
        ("long_name", "\N{MAN}\u200d", False),
        ("long_name", "\N{MAN}\u200dA", False),
        ("long_name", "A\u200d\N{MAN}", False),
        ("long_name", "\N{HEAVY BLACK HEART}\ufe0f\u200d\N{FIRE}", True),
        ("long_name", "\N{MAN}\N{EMOJI MODIFIER FITZPATRICK TYPE-4}\u200d\N{ROCKET}", True),
        ("long_name", "\U0001fbff\u200d\N{ROCKET}", True),  # not assigned yet
        ("long_name", "\u3164", False),
        ("long_name", "\u2800", False),
        ("long_name", "\N{MAN}\N{ZERO WIDTH JOINER}\N{PERSONAL COMPUTER}", True),
    ],
)
def test_a_name_must_fit_and_show_as_what_it_is(column: str, name: str, is_taken: bool) -> None:
    found = _decide(_row(), _user(**{column: name, "role": "ROUTER"}))

    assert _written(found).get(column) == (name if is_taken else None)
    assert _left(found) == ({} if is_taken else {column: LeftOut.NOT_VALID})
    assert "role" in _written(found)  # the rest of the answer counts all the same


# --- time and other writers --------------------------------------------------------------


@pytest.mark.parametrize(
    ("minutes", "is_taken"), [(-60, True), (-2, True), (-1, False), (0, False)]
)
def test_a_row_updated_since_the_answer_came_stays(minutes: int, is_taken: bool) -> None:
    """The answer came one minute ago."""
    row = _row(last_updated_ts=_NOW + timedelta(minutes=minutes))
    found = _decide(row, _user(role="ROUTER"))
    assert bool(found.changes) is is_taken
    assert _left(found) == ({} if is_taken else {"role": Skip.ROW_IS_NEWER})


@pytest.mark.parametrize(("seconds", "is_taken"), [(-1, True), (0, True), (1, False)])
def test_a_later_answer_recorded_meanwhile_stays(seconds: int, is_taken: bool) -> None:
    known = {"hw_model": (Known(_AT + timedelta(seconds=seconds), Nearness.DIRECT),)}
    found = _decide(_row(), _user(hw_model="RAK4631"), known=known)
    assert bool(found.changes) is is_taken


def test_an_answer_from_the_future_is_not_taken() -> None:
    found = _decide(_row(), _user(role="ROUTER"), now=_AT - timedelta(minutes=6))
    assert _left(found) == {"role": Skip.FUTURE_DATED}


def test_a_cell_changed_while_the_node_was_asked_stays() -> None:
    asked = _row(long_name="Old", role="CLIENT")
    found = _decide(_row(long_name="Typed now", role="CLIENT"), _user(), asked=asked)
    assert _left(found) == {"long_name": Skip.CHANGED_SINCE}
    assert _written(found)["role"] == "ROUTER"


def test_a_place_changed_while_the_node_was_asked_stays_whole() -> None:
    asked = _row(gps_lat=51.0, gps_lon=21.0, gps_alt=100)
    found = _decide(_row(gps_lat=51.5, gps_lon=21.0, gps_alt=100), _at(_place()), asked=asked)
    assert found.changes == ()
    assert _left(found) == dict.fromkeys(("gps_lat", "gps_lon", "gps_alt"), Skip.CHANGED_SINCE)


# --- positions ---------------------------------------------------------------------------


@pytest.mark.parametrize("bits", [10, 13, 15, 19, 24])
def test_the_rounding_shows_in_the_values(bits: int) -> None:
    for latitude, longitude in ((50.1234567, 20.1234567), (-33.7654321, -70.1234567)):
        assert stated_bits(_rounded(latitude, bits), _rounded(longitude, bits)) == bits


def test_a_place_as_received_or_typed_counts_as_exact() -> None:
    assert stated_bits(50.1234567, 20.1234567) == 31
    assert stated_bits(50.12, 20.12) > 20
    assert stated_bits(0.0, 0.0) == 0


_EXACT = {"gps_lat": 50.1234567, "gps_lon": 20.1234567, "gps_alt": 300}


@pytest.mark.parametrize("bits", [15, None])
def test_a_rounded_place_around_the_exact_one_on_record_is_no_news(bits: int | None) -> None:
    """Also when the node does not say that it rounds."""
    rounded = dataclasses.replace(_place(bits=15, altitude=400), precision_bits=bits)
    found = _decide(_row(**_EXACT), _at(rounded))
    assert found.changes == ()
    assert _left(found) == dict.fromkeys(("gps_lat", "gps_lon", "gps_alt"), LeftOut.COARSER)


@pytest.mark.parametrize(
    ("updated", "fixed", "is_taken"),
    [
        (None, None, True),
        (-60, None, True),
        (-4, None, False),  # within the grace for the node's clock
        (-60, -30, True),
        (-60, -58, False),
        (-60, -90, False),  # it stood there before the row was written
        (-60, 6, False),  # its clock is wrong
    ],
)
def test_a_rounded_place_elsewhere_is_taken_when_it_is_later(
    updated: int | None, fixed: int | None, is_taken: bool
) -> None:
    def _then(minutes: int) -> datetime:
        return _NOW + timedelta(minutes=minutes)

    row = _row(**_EXACT, last_updated_ts=None if updated is None else _then(updated))
    time = None if fixed is None else int(_then(fixed).timestamp())
    found = _decide(row, _at(_place(51.5, bits=15, time=time)))
    assert ("gps_lat" in _written(found)) is is_taken
    assert _left(found).get("gps_lat") == (None if is_taken else LeftOut.COARSER)


def test_a_place_recorded_since_by_a_probe_dates_the_cell() -> None:
    known = {"gps_lon": (Known(_AT - timedelta(minutes=2), Nearness.DIRECT),)}
    found = _decide(_row(**_EXACT), _at(_place(51.5, bits=15)), known=known)
    assert found.changes == ()


@pytest.mark.parametrize("time", [2**63, -(2**63)])
def test_a_senseless_time_does_not_count(time: int) -> None:
    assert _decide(_row(**_EXACT), _at(_place(51.5, bits=15, time=time))).changes == ()


def test_a_rounded_place_fills_empty_cells_and_replaces_one_as_rounded() -> None:
    rounded = _place(51.5, bits=15)
    empty = _decide(_row(), _at(rounded))
    assert set(_written(empty)) == {"gps_lat", "gps_lon", "gps_alt"}
    before = _place(50.0, bits=15)
    coarse = _row(gps_lat=before.latitude, gps_lon=before.longitude)
    assert "gps_lat" in _written(_decide(coarse, _at(rounded)))


def test_an_exact_place_replaces_a_rounded_one() -> None:
    before = _place(bits=15)
    row = _row(gps_lat=before.latitude, gps_lon=before.longitude, gps_alt=300)
    assert _written(_decide(row, _at(_place()))) == {
        "gps_lat": "50.1234567",
        "gps_lon": "20.1234567",
    }


def test_an_empty_altitude_is_filled_next_to_an_exact_place() -> None:
    row = _row(gps_lat=50.1234567, gps_lon=20.1234567)
    assert _written(_decide(row, _at(_place(bits=15)))) == {"gps_alt": "300"}


def test_a_place_without_an_altitude_leaves_the_recorded_one() -> None:
    row = _row(gps_lat=10.0, gps_lon=10.0, gps_alt=77)
    assert "gps_alt" not in _written(_decide(row, _at(_place(altitude=None))))


@pytest.mark.parametrize(("degrees", "is_taken"), [(0.005, False), (0.02, True)])
def test_a_place_next_to_nowhere_is_not_taken(degrees: float, is_taken: bool) -> None:
    found = _decide(_row(), _at(PositionFacts(degrees, 0.0, None, 32, None)))
    assert bool(found.changes) is is_taken


# --- keys --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("asked", "recorded", "gateway", "named", "doubt"),
    [
        (_KEY, _KEY, _KEY, _KEY, None),
        (_KEY, _KEY, b"", b"", None),
        (b"", b"", b"", _KEY, None),
        (b"", b"", _KEY, _KEY, None),
        (b"", b"", _KEY, b"", None),
        (b"", b"", _OTHER, _KEY, KeyDoubt.GATEWAY_DISAGREES),
        (_KEY, _OTHER, _KEY, _KEY, KeyDoubt.CHANGED_MEANWHILE),
        (b"", _KEY, _KEY, _KEY, KeyDoubt.CHANGED_MEANWHILE),
        (_KEY, b"", _KEY, _KEY, KeyDoubt.CHANGED_MEANWHILE),
    ],
)
def test_what_speaks_against_the_identity(
    asked: bytes, recorded: bytes, gateway: bytes, named: bytes, doubt: KeyDoubt | None
) -> None:
    result = _result(_user(named))
    found = identity_doubt(
        result,
        asked_key=asked,
        recorded_key=recorded,
        gateway_key=gateway,
        keys_of_others=(),
    )
    assert found is doubt


def test_an_answer_under_another_key_is_a_doubt_whatever_else_agrees() -> None:
    result = _result(_user(_KEY), other_key=_OTHER)
    found = identity_doubt(
        result, asked_key=_KEY, recorded_key=_KEY, gateway_key=_KEY, keys_of_others=()
    )
    assert found is KeyDoubt.OTHER_KEY


_WEAK = bytes(range(32))


@pytest.mark.parametrize(
    ("recorded", "gateway", "named", "key", "reason"),
    [
        (b"", _KEY, _KEY, _KEY, None),
        (b"", b"", _KEY, _KEY, LeftOut.KEY_NOT_CONFIRMED),
        (b"", _OTHER, _KEY, _KEY, LeftOut.KEY_NOT_CONFIRMED),
        (b"", _KEY, b"", b"", None),
        (_KEY, _KEY, _KEY, b"", None),
        (b"", _WEAK, _WEAK, _WEAK, LeftOut.KEY_IS_WEAK),
    ],
)
def test_a_first_key_needs_two_sources(
    recorded: bytes, gateway: bytes, named: bytes, key: bytes, reason: LeftOut | None
) -> None:
    result = _result(_user(named))
    assert first_key(result, recorded_key=recorded, gateway_key=gateway) == (key, reason)


def test_no_key_shows_in_a_representation() -> None:
    assert repr(_KEY) not in repr(_result(_user(_KEY), other_key=_KEY))


# --- edge cases --------------------------------------------------------------------------


def test_a_position_of_a_request_without_an_answer_counts_for_nothing() -> None:
    silent = dataclasses.replace(_at(_place(bits=15)), outcome=Outcome.NO_ANSWER)
    assert _decide(_row(**_EXACT), silent) == ProbeDecision()


def test_a_node_that_says_its_position_is_exact_is_believed() -> None:
    """Also where the numbers happen to look rounded."""
    exact = PositionFacts(50.331648, 20.1326592, None, 32, None)
    assert "gps_lat" in _written(_decide(_row(gps_lat=50.3412345, gps_lon=20.1326592), _at(exact)))


@pytest.mark.parametrize(
    ("minutes", "is_taken"), [(None, True), (-61, False), (-60, True), (-59, True), (6, True)]
)
def test_an_exact_place_from_before_the_recorded_one_stays_out(
    minutes: int | None, is_taken: bool
) -> None:
    row = _row(gps_lat=10.1234567, gps_lon=10.1234567, last_updated_ts=_NOW - timedelta(hours=1))
    then = None if minutes is None else int((_NOW + timedelta(minutes=minutes)).timestamp())

    found = _decide(row, _at(_place(time=then)))

    assert ("gps_lat" in _written(found)) is is_taken
    assert _left(found).get("gps_lat") == (None if is_taken else Skip.ROW_IS_NEWER)
    assert _written(found)["gps_alt"] == "300"  # an empty cell loses nothing


def test_an_old_exact_place_is_taken_when_nothing_dates_the_recorded_one() -> None:
    row = _row(gps_lat=10.1234567, gps_lon=10.1234567)
    assert "gps_lat" in _written(_decide(row, _at(_place(time=1_000_000_000))))


def test_a_senseless_time_of_an_exact_place_counts_as_none() -> None:
    row = _row(gps_lat=10.0, gps_lon=10.0, last_updated_ts=_NOW - timedelta(hours=1))
    assert "gps_lat" in _written(_decide(row, _at(_place(time=2**63))))


@pytest.mark.parametrize(("bits", "is_taken"), [(1, False), (9, False), (10, True)])
def test_a_place_that_says_next_to_nothing_fills_no_cell(bits: int, is_taken: bool) -> None:
    found = _decide(_row(), _at(_place(bits=bits)))
    assert bool(found.changes) is is_taken
    assert set(_left(found).values()) == (set() if is_taken else {LeftOut.TOO_COARSE})


@pytest.mark.parametrize(
    ("degrees", "text"),
    [
        (_rounded(50.1234567, 15), "within about 700 m"),
        (_rounded(50.1234567, 20), "within about 20 m"),
        (_rounded(50.1234567, 21), ""),
        (50.1234567, ""),
        (50.5, ""),
    ],
)
def test_a_coordinate_says_how_exact_it_is(degrees: float, text: str) -> None:
    assert rounding_text(str(degrees)) == text


@pytest.mark.parametrize(
    ("recorded", "gateway", "doubt"),
    [
        (b"", b"", KeyDoubt.KEY_OF_ANOTHER_NODE),
        (b"", _OTHER, KeyDoubt.KEY_OF_ANOTHER_NODE),
        (b"", _KEY, KeyDoubt.KEY_OF_ANOTHER_NODE),
        (_KEY, _KEY, None),
    ],
)
def test_a_node_that_names_the_key_of_another_one(
    recorded: bytes, gateway: bytes, doubt: KeyDoubt | None
) -> None:
    found = identity_doubt(
        _result(_user(_KEY)),
        asked_key=recorded,
        recorded_key=recorded,
        gateway_key=gateway,
        keys_of_others={_KEY},
    )
    assert found is doubt


def test_only_an_edited_row_is_no_conflict() -> None:
    assert [doubt for doubt in KeyDoubt if not doubt.is_conflict] == [KeyDoubt.CHANGED_MEANWHILE]

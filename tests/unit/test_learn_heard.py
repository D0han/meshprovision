"""What a record of a device's node list states, by its key and time, and our keys elsewhere."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest

from meshprovision.cli.learning import _is_said_later
from meshprovision.db.nodes import NodeRecord
from meshprovision.learn.decide import (
    CLOCK_GRACE,
    FUTURE_SLACK,
    KEY_COLUMN,
    Change,
    Fact,
    Known,
    Observation,
    Skip,
    Trust,
    decide,
)
from meshprovision.learn.heard import (
    ANOTHER_KEY,
    HeardNode,
    KeyElsewhere,
    KeyState,
    heard_observation,
    key_state,
    keys_elsewhere,
)
from meshprovision.learn.journal import Entry, EntryKind
from meshprovision.learn.sources import name_differences
from meshprovision.nodeid import NodeId, key_derived_id

pytestmark = pytest.mark.unit

_NOW: Final = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
_SECOND: Final = timedelta(seconds=1)
_HILL: Final = NodeId.from_hex("deadbe01")
_BASE: Final = NodeId.from_hex("deadbe0a")
_KEY: Final = bytes(range(1, 33))
_OTHER: Final = bytes(range(2, 34))
_FACTS: Final = {"hw_model": "RAK4631", "role": "CLIENT", "long_name": "Hill top"}


def _row(**changes: Any) -> NodeRecord:
    row = {"node_id": "deadbe01", "long_name": "Hilltop", "role": "ROUTER"}
    return NodeRecord(**{**row, "last_updated_ts": _NOW - timedelta(days=1), **changes})


def _heard(**changes: Any) -> HeardNode:
    record = {"facts": _FACTS, "public_key": _KEY, "last_heard": _NOW - timedelta(hours=1)}
    return HeardNode(_HILL, **{**record, **changes})


def _said(heard: HeardNode, key: bytes = _KEY, *, gateway: NodeId = _BASE) -> Observation:
    found = heard_observation(heard, _row(), key, gateway=gateway, now=_NOW)
    assert found is not None
    return found


@pytest.mark.parametrize(
    ("heard", "recorded", "state", "doubt"),
    [
        (_KEY, _KEY, KeyState.SAME, None),
        (_OTHER, _KEY, KeyState.OTHER, Skip.WRONG_KEY),
        (None, _KEY, KeyState.NOT_HEARD, Skip.NO_KEY),
        (_KEY, b"", KeyState.NOT_RECORDED, None),
        (None, b"", KeyState.NOT_RECORDED, None),
    ],
)
def test_the_key_decides_whether_a_record_counts(
    heard: bytes | None, recorded: bytes, state: KeyState, doubt: Skip | None
) -> None:
    record = _heard(public_key=heard)
    said = _said(record, recorded)

    assert key_state(record, recorded) is state
    assert (said.trust, said.doubt) == (Trust.HEARD, doubt)
    changes = decide(_row(), said, now=_NOW.timestamp()).changes
    assert changes == (() if doubt else (Change("hw_model", "", "RAK4631"),))


def test_with_another_key_only_that_is_stated_and_no_key_at_all() -> None:
    said = _said(_heard(public_key=_OTHER))

    assert {name: fact.value for name, fact in said.facts.items()} == {KEY_COLUMN: ANOTHER_KEY}
    [found] = name_differences(_row(), said)
    assert (found.column, found.recorded, found.fact.value) == ("key", "deadbe01_pub", ANOTHER_KEY)
    assert "public_key" not in repr(_heard())


def test_the_recorded_key_is_no_difference() -> None:
    differs = name_differences(_row(), _said(_heard()))

    assert {found.column for found in differs} == {"role", "long_name"}


def test_a_key_heard_before_the_row_was_updated_is_no_difference() -> None:
    old = _said(_heard(public_key=_OTHER, last_heard=_NOW - timedelta(days=2)))

    assert name_differences(_row(), old) == ()


def test_the_device_itself_is_the_node_from_now_on() -> None:
    own = _heard(facts={"firmware_version": "2.8.4"}, last_heard=None, public_key=None)

    said = _said(own, gateway=_HILL)

    fact = said.facts["firmware_version"]
    assert (said.trust, said.doubt) == (Trust.DIRECT, None)
    assert (fact.source, fact.at, fact.is_dated) == ("device", _NOW, True)


def test_a_device_with_another_key_than_recorded_is_not_believed() -> None:
    said = _said(_heard(public_key=_OTHER), gateway=_HILL)

    assert said.doubt is Skip.WRONG_KEY
    assert set(said.facts) == {KEY_COLUMN}


@pytest.mark.parametrize("last_heard", [None, _NOW + FUTURE_SLACK + _SECOND])
def test_a_record_without_a_time_or_with_a_future_one_states_nothing(
    last_heard: datetime | None,
) -> None:
    record = _heard(last_heard=last_heard)

    assert heard_observation(record, _row(), _KEY, gateway=_BASE, now=_NOW) is None


@pytest.mark.parametrize(
    ("ahead", "at"),
    [
        (_SECOND, _NOW),
        (FUTURE_SLACK, _NOW),
        (-_SECOND, _NOW - _SECOND),
    ],
)
def test_a_time_a_little_ahead_counts_as_now(ahead: timedelta, at: datetime) -> None:
    fact = _said(_heard(last_heard=_NOW + ahead)).facts["hw_model"]

    assert (fact.at, fact.is_dated, fact.source) == (at, False, "gateway deadbe0a")


@pytest.mark.parametrize(
    ("row", "known", "agreed", "is_written"),
    [
        ({}, (), "", True),
        ({"hw_model": "HELTEC_V3"}, (), "", False),
        ({"last_updated_ts": _NOW - timedelta(hours=1) - CLOCK_GRACE}, (), "", False),
        ({"last_updated_ts": _NOW - timedelta(hours=1) - CLOCK_GRACE - _SECOND}, (), "", True),
        ({}, (Known(_NOW, Trust.DIRECT),), "", False),
        ({}, (Known(_NOW - timedelta(hours=1), Trust.HEARD),), "", False),
        ({}, (Known(_NOW - timedelta(hours=2), Trust.AGGREGATOR),), "", True),
        ({}, (), "RAK4631", False),
    ],
)
def test_what_a_device_heard_only_fills_an_empty_cell(
    row: dict[str, Any], known: tuple[Known, ...], agreed: str, is_written: bool
) -> None:
    decision = decide(
        _row(**row),
        _said(_heard()),
        now=_NOW.timestamp(),
        known={"hw_model": known},
        agreed={"hw_model": agreed} if agreed else {},
    )

    assert bool(decision.changes) is is_written


def test_a_website_is_not_told_that_the_node_answered_when_a_device_heard_it() -> None:
    said = Observation(Trust.AGGREGATOR, _said(_heard()).facts)
    known = {"hw_model": (Known(_NOW, Trust.HEARD),)}

    assert decide(_row(), said, now=_NOW.timestamp(), known=known).skip is Skip.ROW_IS_NEWER


@pytest.mark.parametrize(
    ("noted", "said", "later", "is_kept"),
    [
        (Trust.HEARD, Trust.AGGREGATOR, timedelta(), True),
        (Trust.HEARD, Trust.AGGREGATOR, _SECOND, False),
        (Trust.DIRECT, Trust.HEARD, timedelta(), True),
        (Trust.HEARD, Trust.HEARD, timedelta(), False),
        (Trust.AGGREGATOR, Trust.HEARD, timedelta(), False),
    ],
)
def test_older_news_from_farther_away_ends_no_difference(
    noted: Trust, said: Trust, later: timedelta, is_kept: bool
) -> None:
    entry = Entry(
        EntryKind.DIFFERS,
        _NOW,
        "/data/nodes.ods",
        "deadbe01",
        "Hilltop",
        "role",
        "ROUTER",
        "CLIENT",
        "gateway deadbe0a",
        noted,
        _NOW,
    )

    assert _is_said_later(entry, Fact("ROUTER", "loranet", _NOW + later), said) is is_kept


def test_our_key_under_another_id_is_found() -> None:
    derived, stranger = key_derived_id(_KEY), NodeId.from_hex("deadbe99")
    heard = [
        _heard(),
        HeardNode(stranger, public_key=_KEY),
        HeardNode(derived, public_key=_KEY),
        HeardNode(NodeId.from_hex("deadbe98"), public_key=_OTHER),
        HeardNode(NodeId.from_hex("deadbe97")),
    ]

    assert keys_elsewhere(heard, {"deadbe01": _KEY}) == (
        KeyElsewhere(stranger, "deadbe01", is_derived=False),
        KeyElsewhere(derived, "deadbe01", is_derived=True),
    )


def test_a_key_recorded_for_both_nodes_is_left_to_db_verify() -> None:
    heard = [_heard(), HeardNode(_BASE, public_key=_KEY)]

    assert keys_elsewhere(heard, {"deadbe01": _KEY, "deadbe0a": _KEY}) == ()

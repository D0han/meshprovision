"""Which nodes come close to what was typed (:mod:`meshprovision.node_match`)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.node_match import (
    LIST_HINT,
    close_nodes,
    close_to_id,
    did_you_mean,
    missing_node_hint,
)
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_HILLTOP = NodeRecord(node_id="deadbe01", short_name="HT01", long_name="Hilltop")
_MILL = NodeRecord(node_id="deadbe02", short_name="MI02", long_name="Old mill")
_ALICE = NodeRecord(node_id="0a0b0c0d", short_name="BEEF", long_name="Alice-Mobile")
_NUMBER = NodeRecord(node_id="55667788", short_name="1234")
_GONE = NodeRecord(
    node_id="12ab34cd", long_name="Gone", archived_at=datetime(2026, 1, 1, tzinfo=UTC)
)
_ROWS = (_HILLTOP, _MILL, _ALICE, _NUMBER, _GONE)


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("Hilltop", (_HILLTOP,)),
        ("hilltop ", (_HILLTOP,)),
        ("ht01", (_HILLTOP,)),
        ("be02", (_MILL,)),  # the last digits, a factory-default short name
        ("Hiltop", (_HILLTOP,)),
        ("alice mobile", (_ALICE,)),
        ("!deadbex1", (_HILLTOP, _MILL)),  # the closest first
        ("Gone", ()),  # archived: most commands would refuse it
        ("e02", ()),
        ("zzz", ()),
        ("", ()),
        ("!", ()),
    ],
)
def test_the_nodes_that_a_word_may_mean(typed: str, found: tuple[NodeRecord, ...]) -> None:
    assert close_nodes(typed, _ROWS) == found


@pytest.mark.parametrize(
    ("typed", "found"),
    [
        ("deadbe0", (_HILLTOP, _MILL)),  # equally close: in the order of the list
        ("be01", (_HILLTOP,)),
        ("beef", (_ALICE,)),  # a name that reads as a short id
        ("1234", (_NUMBER,)),  # one that reads as a decimal
        ("deadbf02", (_MILL,)),
        ("cafe0001", ()),
        ("12ab34cd", ()),
    ],
)
def test_the_nodes_that_an_unknown_id_may_mean(typed: str, found: tuple[NodeRecord, ...]) -> None:
    assert close_to_id(NodeId.parse(typed), _ROWS)[: len(found) or None] == found


def test_at_most_three_are_named() -> None:
    rows = [NodeRecord(node_id=f"deadbe0{digit}", long_name="Twin") for digit in range(1, 6)]

    assert len(close_nodes("twin", rows)) == 3
    assert len(close_to_id(NodeId.parse("deadbe0f"), rows)) == 3


def test_the_question_names_the_id_first() -> None:
    assert did_you_mean(()) == ""
    assert did_you_mean((_HILLTOP,)) == "Did you mean deadbe01 (Hilltop)?"
    assert did_you_mean((_NUMBER,)) == "Did you mean 55667788 (1234)?"
    assert did_you_mean((_HILLTOP, NodeRecord(node_id="deadbe03"))) == (
        "Did you mean one of: deadbe01 (Hilltop), deadbe03?"
    )


def test_the_hint_for_a_missing_node_always_says_where_the_ids_are() -> None:
    assert missing_node_hint(NodeId.parse("cafe0001"), _ROWS) == LIST_HINT
    assert missing_node_hint(NodeId.parse("be01"), _ROWS, "Look.") == (
        "Did you mean deadbe01 (Hilltop)? Look."
    )

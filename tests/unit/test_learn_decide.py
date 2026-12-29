"""Which observed fact may update a row, by its age and by how near to the node its source is."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.learn.decide import (
    CLOCK_GRACE,
    FUTURE_SLACK,
    RECORDABLE,
    Change,
    Fact,
    Held,
    Known,
    Observation,
    Skip,
    Trust,
    decide,
)

pytestmark = pytest.mark.unit

_THEN: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
_NOW: Final = _THEN.timestamp() + 1
_SECOND: Final = timedelta(seconds=1)
_CHANGE: Final = Change("firmware_version", "2.8.3", "2.8.4")
_SITE, _DIRECT = Trust.AGGREGATOR, Trust.DIRECT


def _row(**changes: Any) -> NodeRecord:
    facts = {
        "node_id": "deadbe01",
        "firmware_version": "2.8.3",
        "last_updated_ts": _THEN - timedelta(days=1),
    }
    return NodeRecord(**{**facts, **changes})


def _said(
    trust: Trust = _SITE,
    *,
    at: datetime = _THEN,
    dated: bool = True,
    doubt: Skip | None = None,
    **values: str,
) -> Observation:
    values = values or {"firmware_version": "2.8.4"}
    return Observation(trust, {c: Fact(v, "loranet", at, dated) for c, v in values.items()}, doubt)


@pytest.mark.parametrize("trust", list(Trust))
def test_a_newer_fact_changes_the_cell(trust: Trust) -> None:
    decision = decide(_row(), _said(trust), now=_NOW)

    assert (decision.changes, decision.held, decision.skip) == ((_CHANGE,), (), None)


@pytest.mark.parametrize(
    ("row", "said", "known", "skip"),
    [
        (_row(archived_at=_THEN), _said(), (), Skip.ARCHIVED),
        (_row(), _said(doubt=Skip.WRONG_KEY), (), Skip.WRONG_KEY),
        (_row(), _said(at=_THEN + FUTURE_SLACK + 2 * _SECOND), (), Skip.FUTURE_DATED),
        # Older than the row; a website's clock gets some grace, the node's own answer needs none.
        (_row(last_updated_ts=_THEN), _said(_DIRECT), (), Skip.ROW_IS_NEWER),
        (_row(last_updated_ts=_THEN - _SECOND), _said(_DIRECT), (), None),
        (_row(last_updated_ts=_THEN - CLOCK_GRACE), _said(), (), Skip.ROW_IS_NEWER),
        (_row(last_updated_ts=_THEN - CLOCK_GRACE - _SECOND), _said(), (), None),
        (_row(last_updated_ts=None), _said(), (), None),
        # A website never undoes what the node said later, or at about the same time.
        (_row(), _said(), (Known(_THEN + _SECOND, _DIRECT),), Skip.DIRECT_IS_NEWER),
        (_row(), _said(), (Known(_THEN - CLOCK_GRACE, _DIRECT),), Skip.DIRECT_IS_NEWER),
        (_row(), _said(), (Known(_THEN - CLOCK_GRACE - _SECOND, _DIRECT),), None),
        # What was recorded from a later time stays, whoever said it.
        # The clock of a website does not hold back what the node says itself.
        (_row(), _said(_DIRECT), (Known(_THEN + CLOCK_GRACE + _SECOND, _SITE),), Skip.ROW_IS_NEWER),
        (_row(), _said(_DIRECT), (Known(_THEN + CLOCK_GRACE, _SITE),), None),
        (_row(), _said(_DIRECT), (Known(_THEN + _SECOND, _DIRECT),), Skip.ROW_IS_NEWER),
        (_row(), _said(_DIRECT), (Known(_THEN - _SECOND, _SITE),), None),
        # The same report again: a person changed the cell since.
        (_row(), _said(), (Known(_THEN, _SITE),), Skip.ROW_IS_NEWER),
        (_row(), _said(_DIRECT), (Known(_THEN, _DIRECT),), None),
        (_row(), _said(dated=False), (), Skip.NOT_DATED),
    ],
)
def test_what_keeps_a_difference_out_of_the_row(
    row: NodeRecord, said: Observation, known: tuple[Known, ...], skip: Skip | None
) -> None:
    decision = decide(row, said, now=_NOW, known={"firmware_version": known})

    assert decision.skip is skip
    assert decision.changes == ((_CHANGE,) if skip is None else ())
    assert decision.held == (() if skip is None else (Held(_CHANGE, skip),))


def test_what_is_not_dated_fills_an_empty_cell_only() -> None:
    said = _said(dated=False, hw_model="RAK4631", firmware_version="2.8.4")

    decision = decide(_row(), said, now=_NOW)

    assert decision.changes == (Change("hw_model", "", "RAK4631"),)
    assert decision.held == (Held(_CHANGE, Skip.NOT_DATED),)
    assert decision.skip is None


@pytest.mark.parametrize("dated", [True, False])
def test_a_website_never_replaces_a_recorded_model(dated: bool) -> None:
    said = _said(dated=dated, hw_model="RAK4631")
    row = _row(hw_model="HELTEC_V3")
    change = Change("hw_model", "HELTEC_V3", "RAK4631")

    assert decide(row, said, now=_NOW).held == (Held(change, Skip.MODEL_IS_RECORDED),)
    assert decide(row, _said(_DIRECT, hw_model="RAK4631"), now=_NOW).changes == (change,)


@pytest.mark.parametrize(
    ("trust", "agreed", "is_held"),
    [
        (_SITE, "2.8.4", True),
        (_SITE, "2.8.4.2612281054", True),
        (_SITE, "2.8.40", False),
        (_SITE, "2.8.2", False),
        (_SITE, "", False),
        (_DIRECT, "2.8.4", False),
    ],
)
def test_a_cell_changed_since_a_website_agreed_is_left_alone(
    trust: Trust, agreed: str, is_held: bool
) -> None:
    decision = decide(_row(), _said(trust), now=_NOW, agreed={"firmware_version": agreed})

    assert decision.held == ((Held(_CHANGE, Skip.CHANGED_SINCE),) if is_held else ())
    assert decision.changes == (() if is_held else (_CHANGE,))


def test_a_longer_form_of_the_agreed_version_is_the_same_one() -> None:
    said = _said(firmware_version="2.8.4.2612281054")

    assert decide(_row(), said, now=_NOW, agreed={"firmware_version": "2.8.4"}).changes == ()


def test_each_cell_is_judged_by_what_was_said_of_it() -> None:
    said = _said(hw_model="RAK4631", firmware_version="2.8.4")
    known = {"firmware_version": (Known(_THEN, _DIRECT),)}

    decision = decide(_row(), said, now=_NOW, known=known)

    assert [change.column for change in decision.changes] == ["hw_model"]


def test_a_website_that_cuts_a_version_short_says_nothing_new() -> None:
    row = _row(firmware_version="2.8.4.2612281054")

    assert decide(row, _said(), now=_NOW).changes == ()
    assert decide(row, _said(_DIRECT), now=_NOW).changes != ()
    # 2.8.40 only begins like it.
    assert decide(_row(firmware_version="2.8.40"), _said(), now=_NOW).changes != ()


def test_an_older_version_is_recorded_and_flagged() -> None:
    [change] = decide(_row(), _said(firmware_version="2.8.2"), now=_NOW).changes

    assert change.is_older


def test_nothing_but_observed_facts_is_ever_written() -> None:
    cells = dict.fromkeys(NodeRecord(node_id="deadbe01").to_row(), "x")
    never = set(cells) - RECORDABLE

    assert {"node_id", "long_name", "role", "region", "ble_pin", "notes", "management"} <= never
    assert decide(_row(), _said(**dict.fromkeys(never, "x")), now=_NOW).skip is Skip.NOT_READ


def test_an_empty_value_never_replaces_one() -> None:
    assert decide(_row(), _said(firmware_version=""), now=_NOW).changes == ()


def test_a_node_without_a_row_changes_nothing() -> None:
    assert decide(None, _said(), now=_NOW).skip is Skip.NOT_IN_DATABASE

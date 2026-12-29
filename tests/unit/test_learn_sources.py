"""What loranet and lorastats say of a node, as dated facts, and how it differs from the row."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest

from meshprovision.datasources.base import SOURCE_LORANET, SOURCE_LORASTATS
from meshprovision.datasources.models import NodeObservation
from meshprovision.db.nodes import NodeRecord
from meshprovision.learn.sources import facts_of, name_differences, newest_facts

pytestmark = pytest.mark.unit

_THEN: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
_REPORT: Final = _THEN - timedelta(hours=5)
_NOW: Final = _THEN.timestamp()


def _seen(source: str = SOURCE_LORANET, **fields: Any) -> NodeObservation:
    known = {"last_seen": _THEN, "last_map_report": _REPORT if source == SOURCE_LORANET else None}
    return NodeObservation(
        node_id="deadbe01", source=source, observed_at=_THEN, **{**known, **fields}
    )


def _row(**changes: Any) -> NodeRecord:
    facts = {"node_id": "deadbe01", "short_name": "Hill", "long_name": "Hilltop", "role": "ROUTER"}
    return NodeRecord(**{**facts, **changes})


def test_a_loranet_version_is_as_old_as_the_map_report() -> None:
    """The node was heard since; the version was not."""
    fact = facts_of(_seen(firmware_version="2.8.4.1234abc"))["firmware_version"]

    assert (fact.value, fact.source, fact.at) == ("2.8.4.1234abc", "loranet", _REPORT)
    assert fact.is_dated


def test_without_a_map_report_a_value_is_not_dated() -> None:
    assert not facts_of(_seen(firmware_version="2.8.4", last_map_report=None))[
        "firmware_version"
    ].is_dated
    assert not facts_of(_seen(SOURCE_LORASTATS, hw_model="RAK4631"))["hw_model"].is_dated


def test_a_source_that_does_not_say_when_states_nothing() -> None:
    assert facts_of(_seen(hw_model="RAK4631", last_seen=None, last_map_report=None)) == {}


@pytest.mark.parametrize(
    "fields",
    [
        {"firmware_version": "2.8"},
        {"firmware_version": "unknown"},
        {"firmware_version": "2.8.4 beta"},
        {"firmware_version": "2.8.4.12-dirty"},
        {"firmware_version": "0.0.0"},
        {"firmware_version": ""},
        {"hw_model": "UNSET"},
        {"hw_model": "PRIVATE_HW"},
        {"hw_model": "64999"},
        {"role": "CAPTAIN"},
        {"region": "UNSET"},
        {"long_name": "  "},
    ],
)
def test_a_value_that_is_not_whole_or_not_known_is_left_out(fields: dict[str, str]) -> None:
    assert facts_of(_seen(**fields)) == {}


def test_the_newest_dated_value_of_the_sources_counts() -> None:
    fresh = _seen(SOURCE_LORASTATS, hw_model="TBEAM", long_name="Other")
    dated = _seen(hw_model="RAK4631")

    facts = newest_facts((fresh, dated), now=_NOW).facts

    assert facts["hw_model"].value == "RAK4631"
    assert facts["long_name"].source == "lorastats"


def test_a_value_dated_in_the_future_does_not_hide_another() -> None:
    wrong_clock = _seen(hw_model="TBEAM", last_map_report=_THEN + timedelta(hours=1))
    other = _seen(SOURCE_LORASTATS, hw_model="RAK4631")

    assert newest_facts((wrong_clock, other), now=_NOW).facts["hw_model"].value == "RAK4631"


def test_an_empty_cell_is_no_difference() -> None:
    said = newest_facts([_seen(short_name="Hill")], now=_NOW)

    assert name_differences(_row(short_name=""), said) == ()
    assert name_differences(_row(short_name="Mill"), said) != ()


def test_a_time_a_little_ahead_counts_as_now() -> None:
    ahead = _seen(firmware_version="2.8.4", last_map_report=_THEN + timedelta(minutes=4))

    assert newest_facts([ahead], now=_NOW).facts["firmware_version"].at == _THEN


def test_names_role_and_region_are_compared() -> None:
    said = newest_facts(
        [_seen(short_name="Hill", long_name="Hill 2", role="CLIENT", region="EU_868")], now=_NOW
    )

    found = name_differences(_row(), said)

    assert [(d.column, d.recorded, d.fact.value) for d in found] == [
        ("long_name", "Hilltop", "Hill 2"),
        ("role", "ROUTER", "CLIENT"),
    ]


@pytest.mark.parametrize(
    "changes", [{"last_updated_ts": _REPORT}, {"archived_at": _THEN}, {"long_name": "Hill 2 "}]
)
def test_a_newer_or_archived_row_differs_in_nothing(changes: dict[str, Any]) -> None:
    said = newest_facts([_seen(long_name="Hill 2")], now=_NOW)

    assert name_differences(_row(**changes), said) == ()

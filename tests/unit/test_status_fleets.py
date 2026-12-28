"""Choosing a report's nodes by fleet, and each fleet's own interval and preset."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from meshprovision.db.fleet_select import select_fleets
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import ManagementMode
from meshprovision.errors import ExitCode, SettingsError, exit_code_for
from meshprovision.nodeid import NodeId
from meshprovision.status.cadence import CadenceSource
from meshprovision.status.fleets import FleetScope
from meshprovision.status.report import StatusOptions, build_report

pytestmark = pytest.mark.unit

_ARCHIVED = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)


def _row(node_id: str, fleet: str = "", *, archived: bool = False) -> NodeRecord:
    return NodeRecord(
        node_id=node_id,
        role="CLIENT",
        management=ManagementMode.TEMPLATE,
        fleet=fleet,
        archived_at=_ARCHIVED if archived else None,
    )


_ROWS = (
    _row("deadbe01", "town"),
    _row("deadbe02"),
    _row("deadbe03", "friends"),
    _row("deadbe04", "town", archived=True),
    _row("deadbe05", "town"),
)
_RECORDS = {row.node: row for row in _ROWS}


def _ids(*hexes: str) -> tuple[NodeId, ...]:
    return tuple(NodeId.from_hex(value) for value in hexes)


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (("town",), ["deadbe01", "deadbe04", "deadbe05"]),
        (("town", "friends"), ["deadbe01", "deadbe03", "deadbe04", "deadbe05"]),
        (("friends", "town", "town"), ["deadbe01", "deadbe03", "deadbe04", "deadbe05"]),
        (("empty",), []),
    ],
)
def test_the_rows_of_the_named_fleets_keep_their_order(
    names: tuple[str, ...], expected: list[str]
) -> None:
    rows = select_fleets(_ROWS, names, defined=("empty",))

    assert [row.node_id for row in rows] == expected


def test_an_unknown_fleet_names_the_known_ones() -> None:
    rows = (*_ROWS, _row("deadbe06", "not a name"))

    with pytest.raises(SettingsError) as caught:
        select_fleets(rows, ("town", "twon"), defined=("hills",))

    assert exit_code_for(caught.value) == ExitCode.CONFIG
    assert "'twon'" in caught.value.message
    assert "friends, hills, town" in (caught.value.hint or "")
    assert "not a name" not in (caught.value.hint or "")


def test_an_unknown_fleet_where_there_is_none() -> None:
    with pytest.raises(SettingsError) as caught:
        select_fleets((_row("deadbe01"),), ("town",), defined=())

    assert "no fleet" in (caught.value.hint or "").lower()


def test_without_a_fleet_every_active_node_is_reported() -> None:
    assert FleetScope().reported(_RECORDS, ()) == _ids(
        "deadbe01", "deadbe02", "deadbe03", "deadbe05"
    )


def test_an_asked_node_is_reported_though_archived() -> None:
    assert FleetScope().reported(_RECORDS, _ids("deadbe04")) == _ids("deadbe04")


def test_a_fleet_leaves_its_archived_nodes_out() -> None:
    assert FleetScope(only=("town",)).reported(_RECORDS, ()) == _ids("deadbe01", "deadbe05")


def test_a_fleet_once_accepted_stays_known() -> None:
    scope = FleetScope(only=("town",)).accepted()

    assert scope.reported({}, ()) == ()


_HOURS = timedelta(hours=1)
_SCOPE = FleetScope(hints={"town": (6 * _HOURS, "SHORT_FAST"), "custom": (12 * _HOURS, None)})
_DEFAULT = (3 * _HOURS, "LONG_FAST")


@pytest.mark.parametrize(
    ("fleet", "expected"),
    [
        ("", _DEFAULT),
        ("undefined", _DEFAULT),
        ("town", (6 * _HOURS, "SHORT_FAST")),
        ("custom", (12 * _HOURS, None)),
    ],
)
def test_a_managed_node_takes_its_own_fleets_settings(fleet: str, expected: object) -> None:
    assert _SCOPE.hints_for(_row("deadbe01", fleet), _DEFAULT) == expected


def test_an_observed_or_unknown_node_takes_none() -> None:
    observed = _row("deadbe01", "town").with_updates(management=ManagementMode.OBSERVED)

    assert _SCOPE.hints_for(observed, _DEFAULT) == (None, None)
    assert _SCOPE.hints_for(None, _DEFAULT) == (None, None)


def test_a_report_judges_two_fleets_by_two_intervals() -> None:
    rows = (_row("deadbe01", "town"), _row("deadbe02", "custom"), _row("deadbe03"))
    options = StatusOptions(
        template_interval=_DEFAULT[0], template_preset=_DEFAULT[1], fleets=_SCOPE
    )

    nodes = build_report(
        records={row.node: row for row in rows},
        observations_by_source={},
        node_ids=[row.node for row in rows],
        now=_ARCHIVED,
        options=options,
    ).nodes

    assert {node.cadence.source for node in nodes} == {CadenceSource.TEMPLATE}
    assert [
        (node.cadence.interval, node.thresholds.offline_after, node.modem_preset) for node in nodes
    ] == [
        (6 * _HOURS, 31.5 * _HOURS, "SHORT_FAST"),
        (12 * _HOURS, 63 * _HOURS, None),
        (3 * _HOURS, 24 * _HOURS, "LONG_FAST"),
    ]

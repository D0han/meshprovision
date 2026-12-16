"""``mesh network keys`` text and JSON: the coverage line and the stale-data line."""

from __future__ import annotations

import io
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from rich.console import Console

from meshprovision.datasources.models import NodeObservation
from meshprovision.health.history import DAY_SECONDS, floor_hour
from meshprovision.network.keys import KeySeen, scan_keys
from meshprovision.network.render import _keys_lines, keys_to_json_dict, render_keys_console
from meshprovision.network.report import NetworkReport, RegionReport
from meshprovision.nodeid import NodeId
from tests.unit.network_fixtures import NOW

pytestmark = pytest.mark.unit

_H = floor_hour(NOW)


def _listed(*nodes: str) -> tuple[NodeObservation, ...]:
    when = datetime.fromtimestamp(NOW, tz=UTC)
    return tuple(
        NodeObservation(node_id=NodeId.from_hex(node), source="lorastats", observed_at=when)
        for node in nodes
    )


def _report(*, fetched_at: float | None = NOW, listed: tuple[str, ...] | None) -> NetworkReport:
    seen = tuple(
        KeySeen(node, "sha256:" + digit * 16, NOW - 600, NOW - 60, (_H,))
        for node, digit in (("a0000001", "1"), ("a0000002", "2"), ("a0000003", "3"))
    )
    scan = scan_keys(seen, (), start=NOW - 30 * DAY_SECONDS)
    nodes = () if listed is None else _listed(*listed)
    region = RegionReport("PL", fetched_at, scan, nodes=nodes)
    return NetworkReport(NOW, 30, (), (region,), None)


def _lines(report: NetworkReport) -> list[str]:
    return [line.plain for line in _keys_lines(report, report.regions[0])]


def test_the_coverage_line_counts_listed_nodes_that_were_visible() -> None:
    lines = _lines(_report(listed=("a0000001", "a0000002", "b0000001", "b0000002")))

    assert lines[1] == (
        "Coverage: 2 of 4 listed nodes visible (only default-channel NodeInfo carries a key); "
        "3 node(s) advertised a key in the window. No finding is not proof of clean."
    )


def test_the_coverage_line_without_a_node_list() -> None:
    lines = _lines(_report(listed=None))

    assert lines[1] == (
        "Coverage: 3 node(s) advertised a key; lorastats' node list not available. "
        "Only default-channel NodeInfo is visible; no finding is not proof of clean."
    )


def test_the_json_coverage() -> None:
    document = keys_to_json_dict(_report(listed=("a0000001", "b0000001")))

    [region] = document["regions"]  # type: ignore[misc]
    assert region["nodes_with_key"] == 3
    assert region["nodes_listed"] == 2
    assert region["coverage"] == {
        "listed": 2,
        "listed_visible": 1,
        "with_key": 3,
        "note": "Only default-channel NodeInfo is visible; no finding is not proof of clean.",
    }
    assert region["stale"] is False


def test_the_json_coverage_without_a_node_list() -> None:
    [region] = keys_to_json_dict(_report(listed=None))["regions"]  # type: ignore[misc]

    assert region["coverage"]["listed"] is None
    assert region["coverage"]["listed_visible"] is None
    assert region["nodes_listed"] is None


@pytest.mark.parametrize(
    ("fetched_at", "line"),
    [
        (
            NOW - 9 * DAY_SECONDS,
            "PL data is 9 days old (older than a week); findings may be out of date",
        ),
        (None, None),
        (NOW - 6 * DAY_SECONDS, None),
    ],
)
def test_a_region_more_than_a_week_old_gets_a_dim_stale_line(
    fetched_at: float | None, line: str | None
) -> None:
    report = _report(fetched_at=fetched_at, listed=None)
    texts = list(_keys_lines(report, report.regions[0]))

    stale = [text for text in texts if "older than a week" in text.plain]
    if line is None:
        assert stale == []
    else:
        assert [text.plain for text in stale] == [line]
        assert "dim" in str(stale[0].style)


def test_the_json_stale_flag() -> None:
    old = keys_to_json_dict(_report(fetched_at=NOW - 9 * DAY_SECONDS, listed=None))
    never = keys_to_json_dict(_report(fetched_at=None, listed=None))

    assert old["regions"][0]["stale"] is True  # type: ignore[index]
    assert never["regions"][0]["stale"] is True  # type: ignore[index]


def test_a_region_without_findings_says_so() -> None:
    lines = _lines(_report(listed=None))

    assert "No key finding." in lines


def test_regions_are_printed_with_a_blank_line_between_them() -> None:
    one = _report(listed=None)
    region = one.regions[0]
    report = NetworkReport(NOW, 30, (), (region, replace(region, region="CZ")), None)
    console = Console(file=io.StringIO(), width=500, color_system=None)

    render_keys_console(report, console=console)

    printed = console.file.getvalue().splitlines()  # type: ignore[attr-defined]
    block = len(_lines(one))
    assert printed[block] == ""
    assert printed[block + 1].startswith("Key scan: CZ,")
    assert printed[:block] == _lines(one)

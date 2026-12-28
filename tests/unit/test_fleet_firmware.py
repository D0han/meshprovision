"""Tests for the comparison behind ``mesh fleet firmware``."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.fleet_firmware import FirmwareReport, LatestSource, report_firmware

pytestmark = pytest.mark.unit

_OLD = "2.8.4.2612171045"
_NEW = "2.8.4.2612262108"
_UPSTREAM = "2.8.4.9634bd4"


def _records(*versions: str) -> tuple[NodeRecord, ...]:
    return tuple(
        NodeRecord(node_id=f"deadbe{index:02x}", firmware_version=version)
        for index, version in enumerate(versions, start=1)
    )


def _behind(report: FirmwareReport) -> list[bool | None]:
    return [node.behind for node in report.nodes]


def test_fork_nodes_are_compared_with_the_newest_one_in_the_database() -> None:
    records = _records(_OLD, _NEW)

    report = report_firmware(records, records)

    assert (report.latest, report.latest_source) == (_NEW, LatestSource.DATABASE)
    assert _behind(report) == [True, False]


def test_an_upstream_or_unknown_version_gets_no_verdict_and_sets_no_latest() -> None:
    """Upstream's 9.9.9 is no newer fork version, and its hash is no number."""
    records = _records(_OLD, "9.9.9.9999999", _UPSTREAM, "2.8.4", "")

    report = report_firmware(records, records)

    assert report.latest == _OLD
    assert _behind(report) == [False, None, None, None, None]


def test_the_build_number_decides_not_the_text() -> None:
    """As text ``v2.8.4...`` sorts after ``2.8.4...``, and ``2.8.10`` before ``2.8.9``."""
    records = _records(f"v{_OLD}", _NEW, "2.8.9.2612010000", "2.8.10.2612270000")

    report = report_firmware(records, records)

    assert report.latest == "2.8.10.2612270000"
    assert _behind(report) == [True, True, True, False]


def test_a_given_latest_replaces_the_databases() -> None:
    records = _records(_OLD, _NEW, _UPSTREAM)

    report = report_firmware(records, records, latest="2.8.4.2612281054")

    assert (report.latest, report.latest_source) == ("2.8.4.2612281054", LatestSource.OPTION)
    assert _behind(report) == [True, True, None]
    assert report.newer_than_latest == ()


def test_a_node_newer_than_the_given_latest_is_not_behind_but_named() -> None:
    records = _records(_OLD, _NEW)

    report = report_firmware(records, records, latest=_OLD)

    assert _behind(report) == [False, False]
    assert [node.record.node_id for node in report.newer_than_latest] == ["deadbe02"]


def test_the_newest_counts_nodes_that_are_not_reported() -> None:
    old, new = _records(_OLD, _NEW)

    report = report_firmware((old,), (old, new))

    assert report.latest == _NEW
    assert _behind(report) == [True]


def test_archived_rows_are_neither_reported_nor_the_newest() -> None:
    old, new = _records(_OLD, _NEW)
    archived = new.with_updates(archived_at=datetime(2026, 11, 2, tzinfo=UTC))

    report = report_firmware((old, archived), (old, archived))

    assert report.latest == _OLD
    assert [node.record.node_id for node in report.nodes] == ["deadbe01"]


def test_without_a_fork_version_there_is_no_latest() -> None:
    records = _records(_UPSTREAM, "")

    report = report_firmware(records, records)

    assert (report.latest, report.latest_source) == (None, None)
    assert _behind(report) == [None, None]


def test_a_latest_that_is_no_fork_version_is_an_error() -> None:
    with pytest.raises(ValueError, match="not a fork version"):
        report_firmware((), (), latest=_UPSTREAM)

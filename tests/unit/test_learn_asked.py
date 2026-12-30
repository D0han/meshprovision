"""``learn/asked.json``: when a node was asked for node info, and how long it is silent."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from meshprovision.cli.probe_asked import left_out_finding, note_node_info
from meshprovision.learn import asked as module
from meshprovision.learn.asked import (
    ASKED_FILENAME,
    Asked,
    last_asked,
    note_asked,
    read_asked,
    silent_until,
)
from meshprovision.nodeid import NodeId
from meshprovision.probe.collect import Outcome, ProbeReply, ProbeResult
from meshprovision.remote.probe_plan import ProbeKind

if TYPE_CHECKING:
    from meshprovision.cli.probe_run import ProbeRun

pytestmark = pytest.mark.unit

_NOON = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
_ANSWERED = Asked(
    "deadbe0a", "deadbe01", _NOON, is_received=True, is_answered=True, recorded_in="/x.ods"
)
_SILENT = replace(_ANSWERED, is_answered=False, recorded_in="")
_LOST = replace(_SILENT, is_received=False)
_MINUTE = timedelta(minutes=1)
_HALF_DAY = timedelta(hours=12)


@pytest.mark.parametrize("other_key", [b"", b"k" * 32])
def test_an_answer_is_not_kept_when_a_later_one_shows_another_key(
    tmp_path: Path, other_key: bytes
) -> None:
    reply = ProbeReply(ProbeKind.NODE_INFO, Outcome.ANSWERED, is_acknowledged=True, at=1000.0)
    ids = NodeId.from_hex("deadbe01"), NodeId.from_hex("deadbe0a")
    result = ProbeResult(*ids, (reply,), other_key=other_key)
    note_node_info(tmp_path, cast("ProbeRun", SimpleNamespace(result=result, node_info_at=990.0)))
    assert bool(read_asked(tmp_path)) is not bool(other_key)


def _hours(hours: float) -> datetime:
    return _NOON + timedelta(hours=hours)


@pytest.mark.parametrize(
    ("asked", "now", "until"),
    [
        (None, _NOON, None),
        (_ANSWERED, _NOON, _NOON + _HALF_DAY),
        (_ANSWERED, _NOON + _HALF_DAY - _MINUTE, _NOON + _HALF_DAY),
        (_ANSWERED, _NOON + _HALF_DAY, None),
        (_SILENT, _hours(3), _NOON + _HALF_DAY),
        (_LOST, _NOON + _MINUTE, None),  # nothing shows that the node got it
        (_ANSWERED, _NOON - _MINUTE, None),  # the clock was set back
    ],
)
def test_a_node_is_silent_for_12_hours_after_a_request_it_got(
    asked: Asked | None, now: datetime, until: datetime | None
) -> None:
    assert silent_until(asked, now) == until


def test_what_is_noted_is_read_again_for_its_own_gateway_and_node(tmp_path: Path) -> None:
    other = replace(_SILENT, gateway="deadbe0b")
    assert read_asked(tmp_path) == ()
    assert note_asked(tmp_path, _ANSWERED)
    assert note_asked(tmp_path, other)

    entries = read_asked(tmp_path)

    assert last_asked(entries, "deadbe0a", "deadbe01") == _ANSWERED
    assert last_asked(entries, "deadbe0b", "deadbe01") == other
    assert last_asked(entries, "deadbe0a", "deadbe02") is None


@pytest.mark.parametrize(
    ("before", "after", "kept"),
    [
        (_ANSWERED, replace(_SILENT, at=_hours(2)), "before"),  # the time runs from the answer
        (_ANSWERED, replace(_LOST, at=_hours(2)), "before"),
        (_SILENT, replace(_LOST, at=_hours(2)), "before"),
        (_SILENT, replace(_SILENT, at=_hours(2)), "after"),
        (_SILENT, replace(_ANSWERED, at=_hours(2)), "after"),
        (_ANSWERED, replace(_ANSWERED, at=_hours(2)), "after"),
        (_ANSWERED, replace(_SILENT, at=_hours(13)), "after"),
        (_LOST, replace(_LOST, at=_hours(2)), "after"),
    ],
)
def test_a_vain_request_does_not_hide_what_keeps_the_node_silent(
    tmp_path: Path, before: Asked, after: Asked, kept: str
) -> None:
    note_asked(tmp_path, before)
    assert note_asked(tmp_path, after)
    assert read_asked(tmp_path) == ({"before": before, "after": after}[kept],)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "[]",
        '{"v": 2, "node_info": []}',
        '{"v": 1, "node_info": 3}',
        json.dumps(
            {
                "v": 1,
                "node_info": [
                    7,
                    {"gateway": "deadbe0a"},
                    {"gateway": "deadbe0a", "node_id": "hill", "at": "2026-12-30T12:00:00+00:00"},
                    {
                        "gateway": "deadbe0a",
                        "node_id": "deadbe01",
                        "at": "2026-12-30T12:00:00",
                        "is_received": True,
                        "is_answered": True,
                    },
                    {
                        "gateway": "deadbe0a",
                        "node_id": "deadbe01",
                        "at": "2026-12-30T12:00:00+00:00",
                        "is_received": "yes",
                        "is_answered": True,
                    },
                ],
            }
        ),
    ],
)
def test_a_file_of_another_shape_counts_as_empty(tmp_path: Path, text: str) -> None:
    path = tmp_path / ASKED_FILENAME
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")
    assert read_asked(tmp_path) == ()


@pytest.mark.parametrize("at", ["0001-01-01T00:00:00+14:00", "9999-12-31T23:59:59-12:00"])
def test_a_date_that_utc_does_not_have_counts_as_absent(tmp_path: Path, at: str) -> None:
    bad = {"gateway": "deadbe0a", "node_id": "deadbe02", "is_received": True, "is_answered": True}
    path = tmp_path / ASKED_FILENAME
    path.parent.mkdir()
    path.write_text(json.dumps({"v": 1, "node_info": [{**bad, "at": at}]}), encoding="utf-8")

    assert read_asked(tmp_path) == ()
    assert note_asked(tmp_path, _ANSWERED)
    assert read_asked(tmp_path) == (_ANSWERED,)


def test_the_file_keeps_the_newest_entries_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(module, "_MAX_ENTRIES", 2)
    for node in ("deadbe01", "deadbe02", "deadbe03"):
        note_asked(tmp_path, replace(_ANSWERED, node=node))
    assert [entry.node for entry in read_asked(tmp_path)] == ["deadbe02", "deadbe03"]


def test_a_file_that_cannot_be_written_is_no_error(tmp_path: Path) -> None:
    (tmp_path / "learn").write_text("a file where the directory belongs", encoding="utf-8")
    assert not note_asked(tmp_path, _ANSWERED)


@pytest.mark.parametrize(
    ("asked", "database", "says"),
    [
        (_ANSWERED, "/x.ods", ("answered at ", "(recorded)")),
        (_ANSWERED, "/y.ods", ("answered at ", "(not recorded in this database)")),
        (_SILENT, "/x.ods", ("asked 3 h ago, unanswered; the node may stay silent",)),
    ],
)
def test_the_plan_says_why_node_info_is_left_out(
    asked: Asked, database: str, says: tuple[str, ...]
) -> None:
    finding = left_out_finding(asked, database=database, now=_hours(3).timestamp())
    assert finding is not None
    for part in (*says, "--force-node-info"):
        assert part in finding.message
    until = (_NOON + _HALF_DAY).astimezone()
    assert f"{until:%H:%M}" in finding.message


def test_nothing_is_left_out_without_a_request_or_after_the_time() -> None:
    assert left_out_finding(None, database="", now=_NOON.timestamp()) is None
    assert left_out_finding(_LOST, database="", now=_NOON.timestamp()) is None
    assert left_out_finding(_SILENT, database="", now=_hours(12).timestamp()) is None

"""The journal of what mesh recorded by itself."""

from __future__ import annotations

import dataclasses
import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import pytest

from meshprovision.db.locking import exclusive_lock
from meshprovision.learn import journal
from meshprovision.learn.decide import Known, Skip, Trust
from meshprovision.learn.journal import (
    JOURNAL_FILENAME,
    OLDER_FILENAME,
    Entry,
    EntryKind,
    append_entries,
    cell_date,
    known_by_column,
    open_differences,
    read_entries,
)

pytestmark = pytest.mark.unit

_THEN: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
_DB: Final = "/data/nodes.ods"
_ENTRY: Final = Entry(
    kind=EntryKind.RECORDED,
    at=_THEN,
    database=_DB,
    node="deadbe01",
    name="Hilltop",
    column="firmware_version",
    before="2.8.3",
    after="2.8.4",
    source="loranet",
    trust=Trust.AGGREGATOR,
    observed_at=_THEN,
)
_DIFFERS: Final = dataclasses.replace(_ENTRY, kind=EntryKind.DIFFERS, reason=Skip.DIRECT_IS_NEWER)


def test_what_is_written_is_read_back_owner_only(tmp_path: Path) -> None:
    assert append_entries(tmp_path, [_ENTRY])
    assert append_entries(tmp_path, [_DIFFERS])

    assert read_entries(tmp_path, _DB) == (_ENTRY, _DIFFERS)
    assert stat.S_IMODE((tmp_path / JOURNAL_FILENAME).stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("trust", "code"), [(Trust.AGGREGATOR, 1), (Trust.DIRECT, 2), (Trust.HEARD, 3)]
)
def test_the_numbers_of_the_sources_keep_their_meaning(
    tmp_path: Path, trust: Trust, code: int
) -> None:
    """Lines from before there was ``HEARD`` have 1 and 2."""
    entry = dataclasses.replace(_ENTRY, trust=trust)
    append_entries(tmp_path, [entry])

    assert f'"trust": {code},' in (tmp_path / JOURNAL_FILENAME).read_text(encoding="utf-8")
    assert read_entries(tmp_path, _DB) == (entry,)


def test_reading_creates_nothing(tmp_path: Path) -> None:
    assert read_entries(tmp_path, _DB) == ()
    assert list(tmp_path.iterdir()) == []


def test_another_database_has_its_own_lines(tmp_path: Path) -> None:
    append_entries(tmp_path, [_ENTRY, dataclasses.replace(_ENTRY, database="/other.ods")])

    assert read_entries(tmp_path, _DB) == (_ENTRY,)


@pytest.mark.parametrize("column", ["ble_pin", "public_key_ref", "notes", "node_id"])
def test_a_line_about_any_other_column_is_never_written(tmp_path: Path, column: str) -> None:
    append_entries(tmp_path, [dataclasses.replace(_ENTRY, column=column), _ENTRY])

    assert (tmp_path / JOURNAL_FILENAME).read_text().count("\n") == 1


def test_a_full_journal_is_kept_as_one_older_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(journal, "MAX_BYTES", 700)
    for number in range(20):
        append_entries(tmp_path, [dataclasses.replace(_ENTRY, after=f"2.8.{number}")])

    after = [entry.after for entry in read_entries(tmp_path, _DB)]
    newest = [f"2.8.{number}" for number in range(20)][-len(after) :]
    assert after == newest
    assert 3 <= len(after) <= 6
    names = {path.name for path in (tmp_path / "learn").iterdir()}
    assert names == {
        Path(JOURNAL_FILENAME).name,
        Path(OLDER_FILENAME).name,
        f"{Path(JOURNAL_FILENAME).name}.lock",
    }


@pytest.mark.parametrize(
    "damage",
    [
        b"{",
        b"[]",
        b'{"v": 2}',
        b"\xff\xfe",
        json.dumps({"v": 1, "kind": "recorded"}).encode(),
    ],
)
def test_a_damaged_line_costs_only_itself(tmp_path: Path, damage: bytes) -> None:
    append_entries(tmp_path, [_ENTRY])
    with (tmp_path / JOURNAL_FILENAME).open("ab") as handle:
        handle.write(damage)  # without its line end, as when a write was cut short

    append_entries(tmp_path, [_DIFFERS])

    assert read_entries(tmp_path, _DB) == (_ENTRY, _DIFFERS)


@pytest.mark.parametrize(
    "change",
    [
        {"column": "ble_pin"},
        {"trust": 9},
        {"kind": "x"},
        {"at": "2026-12-28T12:00:00"},
        {"name": 1},
        {"observed_at": None},
        {"reason": "x"},
    ],
)
def test_a_line_with_a_wrong_field_is_skipped(tmp_path: Path, change: dict[str, object]) -> None:
    append_entries(tmp_path, [_ENTRY])
    path = tmp_path / JOURNAL_FILENAME
    path.write_text(json.dumps({**json.loads(path.read_text()), **change}) + "\n")

    assert read_entries(tmp_path, _DB) == ()


def test_a_journal_that_cannot_be_written_is_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "learn").write_text("a file is in the way")
    assert not append_entries(tmp_path, [_ENTRY])

    other = tmp_path / "other"
    append_entries(other, [_ENTRY])
    monkeypatch.setattr(journal, "_LOCK_SECONDS", 0.0)
    with exclusive_lock(other / JOURNAL_FILENAME):
        assert not append_entries(other, [_ENTRY])
    assert read_entries(other, _DB) == (_ENTRY,)


def test_only_recorded_lines_say_what_a_cell_goes_by() -> None:
    other = dataclasses.replace(_ENTRY, node="deadbe02")

    assert known_by_column([_ENTRY, _DIFFERS, other], "deadbe01") == {
        "firmware_version": (Known(_THEN, Trust.AGGREGATOR),)
    }


@pytest.mark.parametrize(
    ("updated", "expected"),
    [(None, _THEN), (_THEN - timedelta(days=1), _THEN), (_THEN + timedelta(days=1), None)],
)
def test_a_cell_is_from_when_it_was_last_recorded(
    updated: datetime | None, expected: datetime | None
) -> None:
    found = cell_date([_ENTRY], "deadbe01", "firmware_version", updated)

    assert found == (expected or updated)
    assert cell_date([], "deadbe01", "firmware_version", updated) == updated


@pytest.mark.parametrize("kind", [EntryKind.AGREES, EntryKind.RECORDED])
def test_a_difference_ends_with_the_next_line_that_says_so(kind: EntryKind) -> None:
    ended = dataclasses.replace(_ENTRY, kind=kind)

    assert open_differences([_DIFFERS]) == {("deadbe01", "firmware_version"): _DIFFERS}
    assert open_differences([_DIFFERS, ended]) == {}
    assert open_differences([_DIFFERS, ended, _DIFFERS]) != {}


@pytest.mark.parametrize("proof", ["key", "signed", "channel"])
def test_the_proof_of_a_probe_is_kept(tmp_path: Path, proof: str) -> None:
    entry = dataclasses.replace(_ENTRY, column="gps_lat", source="probe", proof=proof)
    append_entries(tmp_path, [entry])
    assert read_entries(tmp_path, _DB) == (entry,)


@pytest.mark.parametrize("change", [{"proof": "x\x1b[31m"}, {"proof": 1}, None])
def test_a_line_without_a_known_proof_has_none(
    tmp_path: Path, change: dict[str, object] | None
) -> None:
    """A line of an earlier version has no such field."""
    append_entries(tmp_path, [dataclasses.replace(_ENTRY, proof="key")])
    path = tmp_path / JOURNAL_FILENAME
    line = json.loads(path.read_text())
    del line["proof"]
    path.write_text(json.dumps({**line, **(change or {})}) + "\n")

    assert read_entries(tmp_path, _DB) == (_ENTRY,)

"""Where a website and the database last agreed."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final

import pytest

from meshprovision.db.locking import exclusive_lock
from meshprovision.learn import agreed
from meshprovision.learn.agreed import AGREED_FILENAME, Agreed, read_agreed, remember_agreed

pytestmark = pytest.mark.unit

_THEN: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
_DB: Final = "/data/nodes.ods"
_CELL: Final = ("deadbe01", "firmware_version")
_FIRST: Final = Agreed("2.8.4", _THEN)


def test_it_is_read_back_by_database_and_owner_only(tmp_path: Path) -> None:
    undated = Agreed("RAK4631")
    assert remember_agreed(tmp_path, _DB, {_CELL: _FIRST, ("deadbe01", "hw_model"): undated})
    assert remember_agreed(tmp_path, "/other.ods", {_CELL: Agreed("2.8.1", _THEN)})

    assert read_agreed(tmp_path, _DB) == {_CELL: _FIRST, ("deadbe01", "hw_model"): undated}
    assert stat.S_IMODE((tmp_path / AGREED_FILENAME).stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("later", "is_kept"),
    [
        (Agreed("2.8.5", _THEN + timedelta(hours=1)), True),
        (Agreed("2.8.3", _THEN - timedelta(hours=1)), False),
        (Agreed("2.8.4", _THEN + timedelta(hours=1)), True),
        (Agreed("2.8.5"), True),
        (Agreed("2.8.4"), False),
    ],
)
def test_only_news_replaces_what_is_kept(tmp_path: Path, later: Agreed, is_kept: bool) -> None:
    remember_agreed(tmp_path, _DB, {_CELL: _FIRST})
    remember_agreed(tmp_path, _DB, {_CELL: later})

    assert read_agreed(tmp_path, _DB) == {_CELL: later if is_kept else _FIRST}


def test_a_time_is_added_to_a_value_without_one(tmp_path: Path) -> None:
    remember_agreed(tmp_path, _DB, {_CELL: Agreed("2.8.4")})
    remember_agreed(tmp_path, _DB, {_CELL: _FIRST})

    assert read_agreed(tmp_path, _DB) == {_CELL: _FIRST}


def test_without_news_nothing_is_written(tmp_path: Path) -> None:
    assert remember_agreed(tmp_path, _DB, {})
    assert list(tmp_path.iterdir()) == []

    remember_agreed(tmp_path, _DB, {_CELL: _FIRST})
    before = (tmp_path / AGREED_FILENAME).stat()
    remember_agreed(tmp_path, _DB, {_CELL: _FIRST})
    assert (tmp_path / AGREED_FILENAME).stat() == before


def test_another_column_is_never_kept(tmp_path: Path) -> None:
    remember_agreed(tmp_path, _DB, {("deadbe01", "ble_pin"): Agreed("x"), _CELL: _FIRST})

    assert "ble_pin" not in (tmp_path / AGREED_FILENAME).read_text()


def test_the_cells_that_changed_longest_ago_go_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agreed, "MAX_CELLS", 2)
    for number in (1, 2, 3):
        remember_agreed(tmp_path, _DB, {(f"deadbe0{number}", "hw_model"): Agreed("RAK4631")})

    assert [node for node, _ in read_agreed(tmp_path, _DB)] == ["deadbe02", "deadbe03"]


@pytest.mark.parametrize(
    "line",
    [
        "x",
        [_DB, "deadbe01", "firmware_version", "2.8.4"],
        [_DB, "deadbe01", "firmware_version", 1, ""],
        [_DB, "deadbe01", "firmware_version", "2.8.4", "x"],
        [_DB, "deadbe01", "firmware_version", "2.8.4", "2026-12-28T12:00:00"],
        [_DB, "deadbe01", "ble_pin", "2.8.4", ""],
        [_DB, "deadbe02", "firmware_version", "2.8.4", "0001-01-01T00:00:00+14:00"],
        [_DB, "deadbe02", "firmware_version", "2.8.4", "9999-12-31T23:59:59-12:00"],
    ],
)
def test_a_damaged_line_costs_only_itself(tmp_path: Path, line: object) -> None:
    remember_agreed(tmp_path, _DB, {_CELL: _FIRST})
    path = tmp_path / AGREED_FILENAME
    document = json.loads(path.read_text())
    path.write_text(json.dumps({**document, "cells": [line, *document["cells"]]}))

    assert read_agreed(tmp_path, _DB) == {_CELL: _FIRST}


@pytest.mark.parametrize("text", ["", "[]", '{"v": 2, "cells": []}', '{"v": 1, "cells": 3}'])
def test_a_damaged_file_reads_as_empty_and_is_replaced(tmp_path: Path, text: str) -> None:
    (tmp_path / "learn").mkdir()
    (tmp_path / AGREED_FILENAME).write_text(text)

    assert read_agreed(tmp_path, _DB) == {}
    assert remember_agreed(tmp_path, _DB, {_CELL: _FIRST})
    assert read_agreed(tmp_path, _DB) == {_CELL: _FIRST}


def test_a_file_that_cannot_be_written_is_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(agreed, "_LOCK_SECONDS", 0.0)
    (tmp_path / "learn").mkdir()
    with exclusive_lock(tmp_path / AGREED_FILENAME):
        assert not remember_agreed(tmp_path, _DB, {_CELL: _FIRST})

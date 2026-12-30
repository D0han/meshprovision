"""When a database was last compared: one time per database, written at most hourly."""

from __future__ import annotations

import json
import stat
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.errors import MeshprovisionError
from meshprovision.learn import looked
from meshprovision.learn.looked import LOOKED_FILENAME, last_look, note_look

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.unit

_THEN: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
_HOUR: Final = timedelta(hours=1)
_DB: Final = "/data/nodes.ods"


def test_it_is_kept_by_database_and_owner_only(tmp_path: Path) -> None:
    assert note_look(tmp_path, _DB, _THEN)
    assert note_look(tmp_path, "/other.ods", _THEN + _HOUR)

    assert last_look(tmp_path, _DB) == _THEN
    assert last_look(tmp_path, "/other.ods") == _THEN + _HOUR
    assert stat.S_IMODE((tmp_path / LOOKED_FILENAME).stat().st_mode) == 0o600


def test_reading_creates_nothing(tmp_path: Path) -> None:
    assert last_look(tmp_path, _DB) is None
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    ("later", "is_written"),
    [(_HOUR - timedelta(seconds=1), False), (_HOUR, True), (-_HOUR, True)],
)
def test_it_is_written_once_an_hour_or_when_the_clock_was_wrong(
    later: timedelta, is_written: bool, tmp_path: Path
) -> None:
    note_look(tmp_path, _DB, _THEN)

    assert note_look(tmp_path, _DB, _THEN + later)

    assert last_look(tmp_path, _DB) == (_THEN + later if is_written else _THEN)


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        '{"v": 2, "databases": {"/data/nodes.ods": "2026-12-28T12:00:00+00:00"}}',
        '{"v": 1, "databases": []}',
        '{"v": 1, "databases": {"/data/nodes.ods": 5}}',
        '{"v": 1, "databases": {"/data/nodes.ods": "yesterday"}}',
        '{"v": 1, "databases": {"/data/nodes.ods": "2026-12-28T12:00:00"}}',
        '{"v": 1, "databases": {"/data/nodes.ods": "0001-01-01T00:00:00+14:00"}}',
        '{"v": 1, "databases": {"/data/nodes.ods": "9999-12-31T23:59:59-12:00"}}',
    ],
)
def test_a_damaged_file_reads_as_never_and_is_replaced(tmp_path: Path, text: str) -> None:
    path = tmp_path / LOOKED_FILENAME
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")

    assert last_look(tmp_path, _DB) is None
    assert note_look(tmp_path, _DB, _THEN)
    assert last_look(tmp_path, _DB) == _THEN


def test_only_so_many_databases_are_kept(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(looked, "_MAX_DATABASES", 2)
    for name in ("a", "b", "c"):
        note_look(tmp_path, name, _THEN)

    document = json.loads((tmp_path / LOOKED_FILENAME).read_text(encoding="utf-8"))
    assert list(document["databases"]) == ["b", "c"]


def test_a_file_that_cannot_be_written_is_no_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _refuse(*_: object, **__: object) -> None:
        raise MeshprovisionError("busy")

    monkeypatch.setattr(looked, "exclusive_lock", _refuse)

    assert not note_look(tmp_path, _DB, _THEN)

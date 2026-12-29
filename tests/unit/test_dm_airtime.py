"""``dm/airtime.py``: the airtime journal is read strictly, and never as empty when damaged."""

from __future__ import annotations

import errno
import json
import os
import stat
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.datasources.json_store import write_json
from meshprovision.dm.airtime import JOURNAL_FILENAME, read_journal, write_journal
from meshprovision.remote.dm_plan import AirtimeCharge

if TYPE_CHECKING:
    from tests.unit.conftest import FsyncEvent

pytestmark = pytest.mark.unit

_ENTRY: dict[str, Any] = {"time": 1_800_000_000.5, "node_id": "deadbe01", "relay_seconds": 2.5}


def _write(tmp_path: Path, document: object) -> Path:
    path = tmp_path / JOURNAL_FILENAME
    path.parent.mkdir()
    text = document if isinstance(document, str) else json.dumps(document)
    path.write_text(text, encoding="utf-8")
    return tmp_path


def test_no_file_is_an_empty_journal_and_creates_nothing(tmp_path: Path) -> None:
    assert read_journal(tmp_path) == ()
    assert list(tmp_path.iterdir()) == []


def test_the_charges_are_read_in_order(tmp_path: Path) -> None:
    second = {**_ENTRY, "node_id": "deadbe02", "time": 1_800_000_100, "command": "ver"}
    cache = _write(tmp_path, {"version": 1, "charges": [_ENTRY, second]})

    assert read_journal(cache) == (
        AirtimeCharge(1_800_000_000.5, "!deadbe01", 2.5),
        AirtimeCharge(1_800_000_100.0, "!deadbe02", 2.5),
    )


@pytest.mark.parametrize(
    "document",
    [
        "",
        "{",
        "[]",
        {"version": 2, "charges": []},
        {"version": 1},
        {"version": 1, "charges": {}},
        {"version": 1, "charges": [_ENTRY, 1]},
        {"version": 1, "charges": [{**_ENTRY, "node_id": "nonsense"}]},
        {"version": 1, "charges": [{**_ENTRY, "node_id": 5}]},
        {"version": 1, "charges": [{**_ENTRY, "time": "now"}]},
        {"version": 1, "charges": [{**_ENTRY, "time": True}]},
        {"version": 1, "charges": [{**_ENTRY, "time": float("nan")}]},
        {"version": 1, "charges": [{**_ENTRY, "time": 10**400}]},
        {"version": 1, "charges": [{**_ENTRY, "relay_seconds": -1}]},
        {"version": 1, "charges": [{**_ENTRY, "relay_seconds": float("inf")}]},
        {"version": 1, "charges": [{"time": 1.0, "node_id": "deadbe01"}]},
    ],
)
def test_a_damaged_journal_is_unknown_not_empty(tmp_path: Path, document: object) -> None:
    assert read_journal(_write(tmp_path, document)) is None


def test_a_journal_too_large_is_unknown(tmp_path: Path) -> None:
    cache = _write(tmp_path, {"version": 1, "charges": [], "pad": "x" * 300_000})

    assert read_journal(cache) is None


def test_something_else_in_its_place_is_unknown(tmp_path: Path) -> None:
    (tmp_path / JOURNAL_FILENAME).mkdir(parents=True)

    assert read_journal(tmp_path) is None


def test_a_dangling_link_is_unknown(tmp_path: Path) -> None:
    path = tmp_path / JOURNAL_FILENAME
    path.parent.mkdir()
    path.symlink_to(tmp_path / "gone")

    assert read_journal(tmp_path) is None


def test_a_journal_that_cannot_be_looked_at_is_unknown(tmp_path: Path) -> None:
    (tmp_path / "dm").write_text("not a directory", encoding="utf-8")

    assert read_journal(tmp_path) is None


def test_what_is_written_is_read_back_and_owner_only(tmp_path: Path) -> None:
    charges = (
        AirtimeCharge(1_800_000_000.5, "!deadbe01", 2.5),
        AirtimeCharge(1_800_000_100.0, "!deadbe02", 0.25),
    )

    assert write_journal(tmp_path, charges)

    path = tmp_path / JOURNAL_FILENAME
    assert read_journal(tmp_path) == charges
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert [entry.name for entry in path.parent.iterdir()] == [path.name]


def test_a_journal_that_cannot_be_written_says_so(tmp_path: Path) -> None:
    (tmp_path / "dm").write_text("not a directory", encoding="utf-8")

    assert not write_journal(tmp_path, ())


@pytest.mark.skipif(sys.platform == "win32", reason="no directory fsync on Windows")
def test_a_charge_is_on_the_disk_before_the_command_goes_out(
    tmp_path: Path, fsync_recorder: list[FsyncEvent]
) -> None:
    assert write_journal(tmp_path, ())

    path = tmp_path / JOURNAL_FILENAME
    ino = path.stat().st_ino
    assert fsync_recorder == [
        ("fsync", ino, False),
        ("replace", ino, False),
        ("fsync", path.parent.stat().st_ino, True),
    ]


@pytest.mark.parametrize(("error", "written"), [(errno.EIO, False), (errno.EINVAL, True)])
def test_a_charge_that_may_not_have_reached_the_disk_is_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: int, written: bool
) -> None:
    """``EINVAL`` says that this filesystem cannot flush at all, which refuses nothing."""

    def _fail(fd: int) -> None:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(error, os.strerror(error))

    monkeypatch.setattr(os, "fsync", _fail)

    assert write_journal(tmp_path, (AirtimeCharge(1.0, "!deadbe01", 1.0),)) is written
    assert bool(read_journal(tmp_path)) is written


def test_the_charge_is_in_the_file_when_it_is_flushed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sizes: list[int] = []

    def _size(fd: int) -> None:
        if stat.S_ISREG(os.fstat(fd).st_mode):
            sizes.append(os.fstat(fd).st_size)

    monkeypatch.setattr(os, "fsync", _size)

    assert write_journal(tmp_path, ())
    assert sizes == [(tmp_path / JOURNAL_FILENAME).stat().st_size]


def test_files_that_can_be_rebuilt_are_not_flushed(
    tmp_path: Path, fsync_recorder: list[FsyncEvent]
) -> None:
    assert write_json(tmp_path / "hint.json", {}, what="hint")
    assert [operation for operation, _, _ in fsync_recorder] == ["replace"]

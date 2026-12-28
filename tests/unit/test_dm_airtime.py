"""``dm/airtime.py``: the airtime journal is read strictly, and never as empty when damaged."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from meshprovision.dm.airtime import JOURNAL_FILENAME, read_journal, write_journal
from meshprovision.remote.dm_plan import AirtimeCharge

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

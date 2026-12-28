"""``dm/store.py``: replies as private files, bounded, and never trusted when read back."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from meshprovision.dm import store as store_module
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import (
    MAX_REPLIES_PER_NODE,
    MAX_REPLY_SIZE,
    ReplyStore,
)
from meshprovision.errors import CacheError, DmReplyError
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_NODE = NodeId.from_hex("deadbe01")
_OTHER = NodeId.from_hex("deadbe02")
_START = datetime(2026, 12, 28, 20, 0, 0, tzinfo=UTC)


class _Clock:
    def __init__(self) -> None:
        self.now = _START

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


@pytest.fixture
def store(tmp_path: Path, clock: _Clock) -> ReplyStore:
    return ReplyStore(tmp_path / "cache" / "dm" / "replies", clock=clock)


def _document(store: ReplyStore, reply_id: str) -> dict[str, object]:
    document: dict[str, object] = json.loads((store.directory / f"{reply_id}.json").read_text())
    return document


def test_a_reply_is_read_back_as_it_was(store: ReplyStore) -> None:
    parts = ("one\r\n\x1b[2J two ", "caf\u00e9 \U0001f98a \udcff")

    added = store.add(_NODE, DmCommand.VER, parts)

    assert added.id == "deadbe01-20261228T200000Z"
    assert (added.node, added.command, added.parts) == (_NODE, DmCommand.VER, parts)
    assert added.stored_at == _START
    assert store.find(added.id) == added
    assert store.of_node(_NODE).replies == (added,)
    assert store.of_node(_OTHER).replies == ()


def test_the_files_are_private_and_say_what_read_them(store: ReplyStore) -> None:
    added = store.add(_NODE, DmCommand.OTA, ["!seed duty 2.0%"])

    assert _document(store, added.id) == {
        "version": 1,
        "node_id": "deadbe01",
        "command": "ota",
        "parser": "ota/1",
        "parts": ["!seed duty 2.0%"],
    }
    assert (store.directory / f"{added.id}.json").stat().st_mode & 0o777 == 0o600
    assert store.directory.stat().st_mode & 0o777 == 0o700
    assert store.directory.parent.stat().st_mode & 0o777 == 0o700


def test_two_replies_in_one_second_are_both_kept_in_order(store: ReplyStore) -> None:
    added = [store.add(_NODE, DmCommand.VER, [f"text {n}"]) for n in range(11)]

    assert added[1].id == "deadbe01-20261228T200000Z-2"
    assert store.of_node(_NODE).replies == tuple(added)


@pytest.mark.parametrize("parts", [[], [""], [" \n", "\t"]])
def test_an_empty_reply_is_refused(store: ReplyStore, parts: list[str]) -> None:
    with pytest.raises(DmReplyError, match="empty"):
        store.add(_NODE, DmCommand.VER, parts)
    assert not store.directory.exists()


def test_the_size_limit(store: ReplyStore) -> None:
    half = MAX_REPLY_SIZE // 2

    added = store.add(_NODE, DmCommand.VER, ["\U0001f98a" * half, "x" * half])
    with pytest.raises(DmReplyError, match="longer than"):
        store.add(_NODE, DmCommand.VER, ["x" * half, "x" * (half + 1)])

    assert store.find(added.id) == added


def test_a_store_that_cannot_be_written_says_so(tmp_path: Path) -> None:
    (tmp_path / "blocker").write_text("")

    with pytest.raises(CacheError, match="could not be stored"):
        ReplyStore(tmp_path / "blocker" / "replies").add(_NODE, DmCommand.VER, ["x"])


def test_a_second_can_hold_only_so_many(store: ReplyStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_module, "_MAX_SAME_SECOND", 1)
    first = store.add(_NODE, DmCommand.VER, ["first"])

    with pytest.raises(CacheError):
        store.add(_NODE, DmCommand.VER, ["second"])
    assert store.of_node(_NODE).replies == (first,)


def test_the_limits_are_those_the_docs_state() -> None:
    assert (MAX_REPLY_SIZE, MAX_REPLIES_PER_NODE, store_module.MAX_REPLIES) == (16384, 50, 1000)


def test_the_oldest_replies_of_a_node_go_first(store: ReplyStore, clock: _Clock) -> None:
    other = store.add(_OTHER, DmCommand.VER, ["x"])
    added = []
    for _ in range(MAX_REPLIES_PER_NODE + 2):
        clock.now += timedelta(seconds=1)
        added.append(store.add(_NODE, DmCommand.VER, ["x"]))

    assert store.of_node(_NODE).replies == tuple(added[2:])
    assert store.of_node(_OTHER).replies == (other,)


def test_the_store_as_a_whole_is_bounded(
    store: ReplyStore, clock: _Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_module, "MAX_REPLIES", 2)
    first = store.add(_OTHER, DmCommand.VER, ["x"])
    clock.now += timedelta(seconds=1)
    second = store.add(_NODE, DmCommand.VER, ["x"])
    # A clock set back: what was just written is the "oldest", and stays.
    clock.now -= timedelta(days=1)
    third = store.add(_NODE, DmCommand.VER, ["x"])

    assert store.find(first.id) is None
    assert store.of_node(_NODE).replies == (third, second)


def test_what_a_killed_write_left_is_removed(store: ReplyStore) -> None:
    store.add(_NODE, DmCommand.VER, ["x"])
    left = store.directory / f"deadbe01-20261228T190000Z.json.tmp-1-{'0' * 32}"
    left.write_text("")
    os.utime(left, (0, 0))

    store.add(_NODE, DmCommand.VER, ["x"])

    assert not left.exists()


def test_files_that_are_no_replies_are_left_alone(store: ReplyStore) -> None:
    store.add(_NODE, DmCommand.VER, ["x"])
    mine = store.directory / "deadbe01-notes.json"
    mine.write_text("{}")

    store.add(_NODE, DmCommand.VER, ["x"])

    assert mine.exists()
    assert store.of_node(_NODE).unusable == 0


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"node_id": "deadbe02"},
        {"command": "reboot"},
        {"command": ["ver"]},
        {"parts": []},
        {"parts": "x"},
        {"parts": [1]},
        {"parts": ["x" * (MAX_REPLY_SIZE + 1)]},
    ],
    ids=str,
)
def test_a_file_of_another_shape_is_counted_not_shown(
    store: ReplyStore, change: dict[str, object]
) -> None:
    added = store.add(_NODE, DmCommand.VER, ["x"])
    document = {**_document(store, added.id), **change}
    (store.directory / f"{added.id}.json").write_text(json.dumps(document))

    assert store.find(added.id) is None
    assert store.of_node(_NODE) == store_module.NodeReplies(replies=(), unusable=1)


@pytest.mark.parametrize("content", ["not json", "[]"])
def test_a_damaged_file_or_a_name_with_no_date_is_unusable(store: ReplyStore, content: str) -> None:
    store.add(_NODE, DmCommand.VER, ["x"])
    (store.directory / "deadbe01-20260101T000000Z.json").write_text(content)
    (store.directory / "deadbe01-20269999T000000Z.json").write_text(content)

    found = store.of_node(_NODE)

    assert (len(found.replies), found.unusable) == (1, 2)


@pytest.mark.parametrize(
    "reply_id",
    ["../deadbe01-20261228T200000Z", "/etc/passwd", "", "deadbe01", "deadbe01-20261228T200000Z\n"],
)
def test_an_id_is_never_a_path(store: ReplyStore, reply_id: str) -> None:
    store.add(_NODE, DmCommand.VER, ["x"])

    assert store.find(reply_id) is None


def test_reading_creates_nothing(store: ReplyStore) -> None:
    assert store.of_node(_NODE) == store_module.NodeReplies(replies=(), unusable=0)
    assert store.find("deadbe01-20261228T200000Z") is None
    assert not store.directory.exists()


def test_a_reply_nobody_asked_mesh_for_has_no_command(store: ReplyStore) -> None:
    added = store.add(_NODE, None, ["OTA installed 2.8.4.2612262108 277/277 seed"])

    assert added.command is None
    assert store.find(added.id) == added
    assert _document(store, added.id)["command"] is None
    assert _document(store, added.id)["parser"] == "ota/1"


def test_a_file_without_the_command_key_is_unusable(store: ReplyStore) -> None:
    added = store.add(_NODE, None, ["text"])
    document = _document(store, added.id)
    del document["command"]
    (store.directory / f"{added.id}.json").write_text(json.dumps(document))

    assert store.find(added.id) is None

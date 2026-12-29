"""``dm/seeds.py``: the notes of image transfers, read strictly, and when one is over."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from meshprovision.dm.ask import Answer, Peer
from meshprovision.dm.listen import ReceivedPacket
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import (
    SEEDS_FILENAME,
    active_seeds,
    end_state,
    last_ota_reply,
    read_seeds,
    with_finishes,
    write_seeds,
)
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import SeedNote

pytestmark = pytest.mark.unit

_AT = 1_800_000_000.0
_VERSION = "2.8.4.2612281054"
_NOTE = SeedNote("!deadbe01", "!deadbe02", _AT, _VERSION)
_ENTRY: dict[str, Any] = {
    "node_id": "deadbe01",
    "target_id": "deadbe02",
    "asked_at": _AT,
    "version": _VERSION,
    "confirmed": False,
    "finished_at": None,
}
_NODE = NodeId.from_hex("deadbe01")
_HEAD = "OTA installed 2.8.4.2612281054 277/277 seed\n"
_VERIFIED = _HEAD + "seed !deadbe02 verified 277/277\n!seed duty 2.0%"
_RESULT = "OTA seed !deadbe02 verified 277/277"
_SENDING = _HEAD + "seed !deadbe02 sending 4/277\n!seed duty 2.0%"


def _file(tmp_path: Path, document: object) -> Path:
    path = tmp_path / SEEDS_FILENAME
    path.parent.mkdir(exist_ok=True)
    path.write_text(document if isinstance(document, str) else json.dumps(document))
    return tmp_path


def _store(tmp_path: Path, at: float) -> ReplyStore:
    return ReplyStore(tmp_path / REPLIES_DIRNAME, clock=lambda: datetime.fromtimestamp(at, tz=UTC))


def test_no_file_is_no_transfer_and_creates_nothing(tmp_path: Path) -> None:
    assert read_seeds(tmp_path) == ()
    assert active_seeds(tmp_path) == ()
    assert list(tmp_path.iterdir()) == []


def test_notes_come_back_as_written_owner_only(tmp_path: Path) -> None:
    notes = (
        _NOTE,
        SeedNote("!deadbe03", "!deadbe04", _AT + 1, _VERSION, confirmed=True, finished_at=_AT + 9),
    )

    assert write_seeds(tmp_path, notes)
    assert read_seeds(tmp_path) == notes
    assert (tmp_path / SEEDS_FILENAME).stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "document",
    [
        "{",
        "[]",
        {"version": 2, "seeds": []},
        {"version": 1},
        {"version": 1, "seeds": {}},
        {"version": 1, "seeds": [_ENTRY, 1]},
        {"version": 1, "seeds": [{**_ENTRY, "node_id": "nonsense"}]},
        {"version": 1, "seeds": [{**_ENTRY, "target_id": 5}]},
        {"version": 1, "seeds": [{**_ENTRY, "asked_at": True}]},
        {"version": 1, "seeds": [{**_ENTRY, "asked_at": -1}]},
        {"version": 1, "seeds": [{**_ENTRY, "asked_at": float("inf")}]},
        {"version": 1, "seeds": [{**_ENTRY, "asked_at": 10**400}]},
        {"version": 1, "seeds": [{**_ENTRY, "asked_at": 1e300}]},
        {"version": 1, "seeds": [{**_ENTRY, "confirmed": "yes"}]},
        {"version": 1, "seeds": [{**_ENTRY, "version": 2}]},
        {"version": 1, "seeds": [{**_ENTRY, "state": 3}]},
        {"version": 1, "seeds": [{**_ENTRY, "finished_at": "yesterday"}]},
        {"version": 1, "seeds": [{k: v for k, v in _ENTRY.items() if k != "version"}]},
        {"version": 1, "seeds": [{k: v for k, v in _ENTRY.items() if k != "finished_at"}]},
    ],
)
def test_a_damaged_file_is_unknown_not_empty(tmp_path: Path, document: object) -> None:
    cache = _file(tmp_path, document)

    assert read_seeds(cache) is None
    assert active_seeds(cache) is None


@pytest.mark.parametrize(
    ("text", "after", "command", "over"),
    [
        (_VERIFIED, 60.0, DmCommand.OTA, True),
        (_VERIFIED, 60.0, None, True),  # received by `mesh dm listen`
        (_VERIFIED, -60.0, DmCommand.OTA, False),  # an earlier transfer's
        (_VERIFIED.replace("deadbe02", "deadbe09"), 60.0, DmCommand.OTA, False),
        (_SENDING, 60.0, DmCommand.OTA, False),
        (_HEAD, 60.0, DmCommand.OTA, False),  # says nothing about a transfer
        # Another version, or none named: the line may be left from an earlier transfer.
        (_VERIFIED.replace("2612281054", "2612262108"), 60.0, DmCommand.OTA, False),
        (_VERIFIED.removeprefix(_HEAD), 60.0, DmCommand.OTA, False),
        (_VERIFIED, 60.0, DmCommand.VER, False),  # not read as a reply to !ota
        (_RESULT, 60.0, None, True),  # the sender's own message names no version
        (_RESULT, 60.0, DmCommand.VER, True),  # it may come after any command
        ("DIR 1/1 n=0\n" + _RESULT, 60.0, DmCommand.DIRECTS, True),
        (_RESULT, -60.0, None, False),
        (_RESULT.replace("deadbe02", "deadbe09"), 60.0, None, False),
        (_RESULT.replace("verified", "sending"), 60.0, None, False),
    ],
)
def test_only_a_later_end_named_for_the_target_ends_a_transfer(
    tmp_path: Path, text: str, after: float, command: DmCommand | None, over: bool
) -> None:
    write_seeds(tmp_path, (_NOTE,))
    store = _store(tmp_path, _AT + after)
    stored = store.add(_NODE, command, [text])

    assert (end_state(_NOTE, stored) == "verified") is over
    assert active_seeds(tmp_path) == (() if over else (_NOTE,))
    [seen] = with_finishes(tmp_path, (_NOTE,))
    assert seen.finished_at == (_AT + after if over else None)


def test_a_finish_in_the_note_needs_no_stored_reply(tmp_path: Path) -> None:
    done = dataclasses.replace(_NOTE, finished_at=_AT + 60)
    write_seeds(tmp_path, (done,))
    _store(tmp_path, _AT + 900).add(_NODE, DmCommand.OTA, [_VERIFIED])

    assert active_seeds(tmp_path) == ()
    assert with_finishes(tmp_path, (done,)) == (done,)  # the first one counts


def test_a_reply_of_another_node_ends_nothing(tmp_path: Path) -> None:
    store = _store(tmp_path, _AT + 60)
    stored = store.add(NodeId.from_hex("deadbe03"), DmCommand.OTA, [_VERIFIED])

    assert end_state(_NOTE, stored) is None
    assert with_finishes(tmp_path, (_NOTE,)) == (_NOTE,)


def test_the_last_ota_reply_is_the_newest_mesh_can_tell_is_one(tmp_path: Path) -> None:
    assert last_ota_reply(_store(tmp_path, _AT), _NODE) is None
    _store(tmp_path, _AT).add(_NODE, DmCommand.OTA, [_SENDING])
    newest = _store(tmp_path, _AT + 1).add(_NODE, DmCommand.OTA, ["a form not known"])
    _store(tmp_path, _AT + 2).add(_NODE, DmCommand.HELP, ["x"])
    _store(tmp_path, _AT + 3).add(_NODE, None, ["hello"])

    assert last_ota_reply(_store(tmp_path, _AT), _NODE) == newest


@pytest.mark.parametrize(
    ("state", "line_ends", "result_ends"),
    [
        ("idle", False, False),
        ("starting", False, False),
        ("sending", False, False),
        ("sent", False, True),  # the receiver may still confirm, until the sender gives up
        ("verified", True, True),
        ("failed", True, True),
        ("aborted", True, True),
        ("timeout", True, True),
        ("refused", True, True),
        ("no-image", True, True),
        ("stopped", True, True),
        ("busy", True, True),
    ],
)
def test_the_states_that_end_a_transfer(
    tmp_path: Path, state: str, line_ends: bool, result_ends: bool
) -> None:
    store = _store(tmp_path, _AT + 60)
    line = store.add(_NODE, DmCommand.OTA, [f"{_HEAD}seed !deadbe02 {state} 5/277"])
    result = store.add(_NODE, None, [f"OTA seed !deadbe02 {state} 5/277"])

    assert end_state(_NOTE, line) == (state if line_ends else None)
    assert end_state(_NOTE, result) == (state if result_ends else None)


def test_a_transfer_that_ended_without_the_image_is_not_received(tmp_path: Path) -> None:
    write_seeds(tmp_path, (_NOTE,))
    _store(tmp_path, _AT + 60).add(_NODE, None, ["OTA seed !deadbe02 timeout 5/277"])

    [seen] = with_finishes(tmp_path, (_NOTE,))
    assert write_seeds(tmp_path, (seen,))

    assert (seen.state, seen.finished_at, seen.received) == ("timeout", _AT + 60, False)
    assert read_seeds(tmp_path) == (seen,)


def test_a_finished_note_of_an_older_mesh_was_verified(tmp_path: Path) -> None:
    cache = _file(tmp_path, {"version": 1, "seeds": [{**_ENTRY, "finished_at": _AT + 9}]})

    [note] = read_seeds(cache) or ()

    assert (note.state, note.received) == ("", True)


def test_a_result_is_no_answer_about_the_image_held(tmp_path: Path) -> None:
    ota = _store(tmp_path, _AT).add(_NODE, DmCommand.OTA, [_SENDING])
    _store(tmp_path, _AT + 1).add(_NODE, DmCommand.OTA, [_RESULT])
    _store(tmp_path, _AT + 2).add(_NODE, None, [_RESULT])

    assert last_ota_reply(_store(tmp_path, _AT), _NODE) == ota


def test_a_command_with_an_answer_did_leave_the_gateway() -> None:
    """Whatever the gateway reported before it."""
    gateway, key = NodeId.from_hex("deadbe0a"), bytes(32)
    answer = Answer(gateway=gateway, target=Peer(_NODE, key), sent_at=_AT, deadline=9.0)
    answer.add_routing(int(gateway), "PKI_FAILED")
    before = answer.never_left
    answer.add(
        ReceivedPacket(
            sender=int(_NODE),
            to=int(gateway),
            text="x",
            pki_encrypted=True,
            public_key=key,
            rx_time=int(_AT),
            packet_id=1,
        ),
        now=1.0,
    )

    assert (before, answer.never_left) == (True, False)


_BUSY_NOTE = dataclasses.replace(_NOTE, state="busy", confirmed=False)


@pytest.mark.parametrize(
    ("command", "text", "state"),
    [
        (DmCommand.OTA, "OTA none\n!seed duty 2.0%", "busy"),
        (None, "OTA none\n!seed duty 2.0%", "busy"),
        (DmCommand.OTA, f"{_HEAD}seed !deadbe09 failed 5/277", "busy"),
        (DmCommand.OTA, f"{_HEAD}seed !deadbe09 sending 5/277", None),
        (DmCommand.OTA, f"{_HEAD}seed !deadbe09 starting 0/277", None),
        (DmCommand.OTA, f"{_HEAD}node receiving", None),
        (DmCommand.OTA, f"{_HEAD}node verifying", None),
        (DmCommand.OTA, f"{_HEAD}node installing", None),
        (DmCommand.OTA, f"{_HEAD}node ready", "busy"),
        (DmCommand.OTA, f"{_HEAD}something new", None),
        (DmCommand.OTA, "a form not known", None),
        (DmCommand.HELP, "x", None),
        (DmCommand.SEED, "BUSY (another transfer or seed running, see !ota)", None),
        (None, "OTA seed !deadbe02 verified 277/277", "verified"),
        (None, "OTA seed !deadbe09 verified 277/277", None),
    ],
)
def test_the_note_of_a_busy_node_ends_once_it_says_that_nothing_runs(
    tmp_path: Path, command: DmCommand | None, text: str, state: str | None
) -> None:
    stored = _store(tmp_path, _AT + 60).add(_NODE, command, [text])

    assert end_state(_BUSY_NOTE, stored) == state
    if state == "busy":
        assert end_state(_NOTE, stored) is None  # any other note waits for its own end


_STARTED = "OK seeding !deadbe02 at 2% airtime; result follows. !ota shows progress"
_FAILED = "OTA seed !deadbe02 failed 5/277"


@pytest.mark.parametrize(
    ("parts", "state"),
    [
        ([_FAILED, _STARTED], None),  # of the transfer before
        ([_FAILED, "ALREADY seeding !deadbe02"], None),
        ([_STARTED, _FAILED], "failed"),
        ([_FAILED, _STARTED, "OTA seed !deadbe02 no-image 0/277"], "no-image"),
        ([_FAILED], "failed"),
    ],
)
def test_a_result_before_the_answer_to_seed_is_of_an_earlier_transfer(
    tmp_path: Path, parts: list[str], state: str | None
) -> None:
    stored = _store(tmp_path, _AT + 60).add(_NODE, DmCommand.SEED, parts)

    assert end_state(_NOTE, stored) == state

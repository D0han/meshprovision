"""The notes of ``!install``, and the facts read from the stored replies."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meshprovision.dm.installs import (
    INSTALLS_FILENAME,
    install_facts,
    read_installs,
    with_install,
    write_installs,
)
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import InstallNote

pytestmark = pytest.mark.unit

NODE = NodeId.from_hex("deadbe01")
READY = "OTA ready 2.8.4.2612281054 277/277 seed\nnode ready\n!seed duty 2.0%"
INSTALLED = "OTA installed 2.8.4.2612281054 277/277 seed\n!seed duty 2.0%"


def _store(cache: Path, text: str, *, at: int, command: DmCommand | None = DmCommand.OTA) -> str:
    clock = datetime.fromtimestamp(at, tz=UTC)
    store = ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: clock)
    return store.add(NODE, command, [text]).id


def test_notes_are_written_owner_only_and_read_back(tmp_path: Path) -> None:
    notes = (InstallNote("!deadbe01", 1000.5), InstallNote("!deadbe02", 2000.0))

    assert read_installs(tmp_path) == ()
    assert write_installs(tmp_path, notes)
    assert read_installs(tmp_path) == notes
    assert (tmp_path / INSTALLS_FILENAME).stat().st_mode & 0o777 == 0o600


def test_a_note_is_flushed_to_the_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A power cut just after the command went out must not lose it."""
    options: list[dict[str, object]] = []

    def _write(*_: object, **kwargs: object) -> bool:
        options.append(kwargs)
        return True

    monkeypatch.setattr("meshprovision.dm.installs.write_json", _write)

    assert write_installs(tmp_path, ())
    assert [option["durable"] for option in options] == [True]


@pytest.mark.parametrize(
    "document",
    [
        "{",
        "[]",
        {"version": 2, "installs": []},
        {"version": 1, "installs": {}},
        {"version": 1, "installs": [1]},
        {"version": 1, "installs": [{"node_id": "xyz", "asked_at": 1.0}]},
        {"version": 1, "installs": [{"node_id": 7, "asked_at": 1.0}]},
        {"version": 1, "installs": [{"node_id": "deadbe01", "asked_at": True}]},
        {"version": 1, "installs": [{"node_id": "deadbe01", "asked_at": -1}]},
        {"version": 1, "installs": [{"node_id": "deadbe01"}]},
    ],
)
def test_a_damaged_file_is_not_an_empty_one(tmp_path: Path, document: object) -> None:
    path = tmp_path / INSTALLS_FILENAME
    path.parent.mkdir()
    path.write_text(document if isinstance(document, str) else json.dumps(document))

    assert read_installs(tmp_path) is None


def test_a_file_that_cannot_be_looked_at_is_not_a_missing_one(tmp_path: Path) -> None:
    (tmp_path / "dm").write_text("a file, not a directory")

    assert read_installs(tmp_path) is None


@pytest.mark.parametrize(("age", "kept"), [(3600, True), (3601, False)])
def test_a_note_stays_while_an_answer_from_before_it_could_still_count(
    age: int, kept: bool
) -> None:
    other, new = InstallNote("!deadbe02", 9000.0 - age), InstallNote("!deadbe01", 9000.0)

    assert with_install((other,), new) == ((other, new) if kept else (new,))


def test_a_new_note_replaces_the_nodes_own_and_drops_the_old_ones() -> None:
    old, other = InstallNote("!deadbe03", 100.0), InstallNote("!deadbe02", 5000.0)
    mine, new = InstallNote("!deadbe01", 4999.0), InstallNote("!deadbe01", 5001.0)

    assert with_install((old, other, mine), new) == (other, new)


def test_the_facts_are_those_of_the_newest_ota_reply(tmp_path: Path) -> None:
    _store(tmp_path, INSTALLED, at=1000)
    newest = _store(tmp_path, READY, at=2000)
    _store(tmp_path, "OK installing", at=3000, command=DmCommand.INSTALL)

    facts = install_facts(tmp_path, NODE)

    assert facts.reply is not None
    assert (facts.reply.id, facts.reply.stored_at) == (newest, 2000.0)
    assert (facts.reply.state, facts.reply.version) == ("ready", "2.8.4.2612281054")
    assert (facts.reply.done, facts.reply.total) == (277, 277)
    assert facts.reply.parts == (READY,)
    assert (facts.notes, facts.confirmed_id) == ((), "")


def test_a_reply_nobody_asked_for_counts_when_it_is_an_ota_one(tmp_path: Path) -> None:
    newest = _store(tmp_path, READY, at=2000, command=None)

    reply = install_facts(tmp_path, NODE).reply

    assert reply is not None
    assert (reply.id, reply.state) == (newest, "ready")


def test_text_of_another_form_hides_an_older_ready_one(tmp_path: Path) -> None:
    _store(tmp_path, READY, at=1000)
    _store(tmp_path, "OTA erasing", at=2000)

    reply = install_facts(tmp_path, NODE).reply

    assert reply is not None
    assert (reply.state, reply.done, reply.total) == ("", 0, 0)


_VER = "FW 2.8.4.2612281054 @abcdef0 rak4631-tiny-router\nup 0d 00h03m, reset soft\n"


@pytest.mark.parametrize("command", [DmCommand.VER, None])
def test_the_newest_ver_answer_after_it_is_a_fact_too(
    tmp_path: Path, command: DmCommand | None
) -> None:
    copy = "OTA {} 2.8.4.2612281054 277/277 seed"
    _store(tmp_path, READY, at=2000)
    _store(tmp_path, _VER + copy.format("ready"), at=3000, command=command)
    newest = _store(tmp_path, _VER + copy.format("installed"), at=4000, command=command)
    _store(tmp_path, _VER, at=5000, command=command)  # says nothing of a copy

    later = install_facts(tmp_path, NODE).later

    assert later is not None
    assert (later.id, later.state, later.stored_at) == (newest, "installed", 4000.0)


def test_a_ver_answer_from_before_it_does_not_count(tmp_path: Path) -> None:
    _store(tmp_path, _VER + "OTA installed 2.8.4.2612281054 277/277 seed", at=1000)
    _store(tmp_path, _VER + INSTALLED.split("\n")[0], at=1500, command=DmCommand.VER)
    _store(tmp_path, READY, at=2000)

    assert install_facts(tmp_path, NODE).later is None


_NOT_READY = "NOT READY (image incomplete or unverified, see !ota)"


@pytest.mark.parametrize("command", [DmCommand.INSTALL, None])
@pytest.mark.parametrize(
    ("text", "at", "declined"),
    [
        (_NOT_READY, 3000, "not_ready"),
        ("ALREADY installed (running this image)", 3000, "already_installed"),
        ("BUSY (transfer or seed running, see !ota)", 3000, ""),  # says nothing of the image
        ("OK installing, rebooting in a few seconds", 3000, ""),
        (_NOT_READY, 1000, ""),
    ],
)
def test_an_install_declined_after_the_ota_answer_is_a_fact(
    tmp_path: Path, command: DmCommand | None, text: str, at: int, declined: str
) -> None:
    _store(tmp_path, READY, at=2000)
    _store(tmp_path, text, at=at, command=command)

    assert install_facts(tmp_path, NODE).declined == declined


def test_without_a_reply(tmp_path: Path) -> None:
    assert install_facts(tmp_path, NODE).reply is None
    assert list(tmp_path.iterdir()) == []

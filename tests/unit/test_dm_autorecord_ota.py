"""What an answer to ``!ota``, and every other kind of reply, changes in its sender's row."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.dm.autorecord import (
    Change,
    Skip,
    decide,
    decide_stored,
    known_from_replies,
    source_of,
    stated_facts,
)
from meshprovision.dm.known_versions import is_left_over, running_version
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import StoredReply
from meshprovision.learn.decide import Known, Trust
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_NODE: Final = NodeId.from_hex("deadbe01")
_ROW_AT: Final = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
_NOW: Final = (_ROW_AT + timedelta(days=30)).timestamp()
_KEY: Final = b"\x01" * 32
A: Final = "2.8.3.2611010000"
B: Final = "2.8.4.2612262108"
C: Final = "2.8.4.2612281054"
_BUILD: Final = "rak4631-tiny-router"
_REPLIES: Final = Path(__file__).parent / "dm_replies"


def _reply(text: str, *, days: float = 1, command: DmCommand | None = DmCommand.OTA) -> StoredReply:
    at = _ROW_AT + timedelta(days=days)
    return StoredReply(f"deadbe01-{at:%Y%m%dT%H%M%SZ}", _NODE, command, at, (text,))


def _ota(state: str, version: str = C, *, days: float = 1, parts: str = "277/277") -> StoredReply:
    return _reply(f"OTA {state} {version} {parts}\n!seed duty 2.0%", days=days)


def _ver(version: str, *, days: float = 1, more: str = "") -> StoredReply:
    text = f"FW {version} @dc1a0f4 {_BUILD}{more}"
    return _reply(text, days=days, command=DmCommand.VER)


def _row(**changes: Any) -> NodeRecord:
    facts = {
        "node_id": "deadbe01",
        "firmware_version": B,
        "build_env": _BUILD,
        "last_updated_ts": _ROW_AT,
    }
    return NodeRecord(**{**facts, **changes})


# --- every kind of reply ----------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "facts"),
    [
        ("ver-1", {"firmware_version", "build_env", "bootloader_version"}),
        ("ota-1", {"firmware_version"}),
        ("ota-1-sending", {"firmware_version"}),
        ("ota-1-verified", {"firmware_version"}),
        ("ota-1-none", set()),
        ("ota-1-ready", set()),
        ("ota-1-receiving", set()),
        ("directs-1", set()),
        ("directs-1-clock", set()),
        ("help-1", set()),
        ("install-1", set()),
        ("seed-1", set()),
        ("seed-1-already", set()),
        ("seed-stop-1", set()),
        ("seed-result-1", set()),
    ],
)
def test_which_kinds_of_reply_state_a_fact_of_their_sender(name: str, facts: set[str]) -> None:
    captured = json.loads((_REPLIES / f"{name}.json").read_text(encoding="utf-8"))
    command = None if captured["command"] is None else DmCommand(captured["command"])
    reply = StoredReply("x", _NODE, command, _ROW_AT, tuple(captured["parts"]))

    assert set(stated_facts(reply)) == facts


def test_the_table_above_has_every_captured_reply() -> None:
    marks = test_which_kinds_of_reply_state_a_fact_of_their_sender.pytestmark  # type: ignore[attr-defined]
    [cases] = [mark.args[1] for mark in marks if mark.name == "parametrize"]

    assert {name for name, _ in cases} == {path.stem for path in _REPLIES.glob("*.json")}


@pytest.mark.parametrize(
    "text",
    [
        *(f"OTA {state} {C} 277/277 seed" for state in ("rx", "verify", "ready", "failed")),
        f"OTA installed {C} 276/277 seed",
        f"OTA installing {C} 277/277 seed",
        f"OTA ? {C} 277/277",
        "OTA installed 2.8.4 277/277",
        "ALREADY installed (running this image)",
        "OK installing, rebooting in a few seconds",
    ],
)
@pytest.mark.parametrize("command", [DmCommand.OTA, DmCommand.INSTALL, None])
def test_only_a_whole_installed_image_states_a_version(
    text: str, command: DmCommand | None
) -> None:
    assert stated_facts(_reply(text, command=command)) == {}


def test_the_journal_tells_the_two_sources_apart() -> None:
    assert source_of(_ver(C)) == "reply"
    assert source_of(_ver(C, more=f"\nOTA installed {B} 277/277")) == "reply"
    assert source_of(_ota("installed")) == "ota reply"


# --- the guards of one reply ------------------------------------------------------


def test_a_newer_installed_image_changes_the_version_only() -> None:
    reply = _ota("installed")

    decision = decide(_row(), reply, (reply,), now=_NOW, sender_key=_KEY, recorded_key=_KEY)

    assert decision.skip is None
    assert decision.changes == (Change("firmware_version", B, C),)


@pytest.mark.parametrize("recorded", ["", "2.8.4"])
def test_it_fills_an_empty_or_shorter_version(recorded: str) -> None:
    reply = _ota("installed")

    decision = decide(_row(firmware_version=recorded), reply, (reply,), now=_NOW)

    assert (decision.skip, len(decision.changes)) == (None, 1)


_INSTALLED: Final = _ota("installed", days=2)
_KEPT: Final = f"\nOTA installed {C} 277/277"


@pytest.mark.parametrize(
    ("row", "reply", "others", "more", "skip"),
    [
        (_row(), _ota("ready"), (), {}, Skip.NOT_READ),
        (None, _INSTALLED, (), {}, Skip.NOT_IN_DATABASE),
        (_row(archived_at=_ROW_AT), _INSTALLED, (), {}, Skip.ARCHIVED),
        (_row(), _INSTALLED, (), {"sender_key": b"\x02" * 32}, Skip.WRONG_KEY),
        (_row(), _INSTALLED, (), {"sender_key": b""}, Skip.NO_KEY),
        (_row(), _INSTALLED, (), {"sender_key": _KEY, "recorded_key": b""}, Skip.NO_KEY),
        (_row(), _reply(f"OTA installed {C} 277/277\nBAT 87%"), (), {}, Skip.PARTLY_READ),
        (_row(), _ota("installed", days=31), (), {}, Skip.FUTURE_DATED),
        (_row(), _ota("installed", days=-1), (), {}, Skip.ROW_IS_NEWER),
        (_row(), _ota("installed", A, days=0), (), {}, Skip.ROW_IS_NEWER),
        (_row(), _INSTALLED, (_ota("installed", days=3),), {}, Skip.NOT_NEWEST),
        (_row(), _INSTALLED, (_ver(B, days=3),), {}, Skip.NOT_NEWEST),
        # No newer than the row, or of an order nobody can tell.
        (_row(), _ota("installed", A), (), {}, Skip.IMAGE_IN_DOUBT),
        (_row(firmware_version="2.8.4.b91ac37"), _INSTALLED, (), {}, Skip.IMAGE_IN_DOUBT),
        # Older than what the node said runs, which is not in the row.
        (
            _row(firmware_version=A),
            _ota("installed", B, days=2),
            (_ver(C),),
            {},
            Skip.IMAGE_IN_DOUBT,
        ),
        # Installed already when the device was read, and ran the recorded version.
        (_row(), _INSTALLED, (_ota("installed", days=-1),), {}, Skip.IMAGE_IN_DOUBT),
        # Installed already when ver named another version.
        (
            _row(),
            _INSTALLED,
            (_ver(B, more=_KEPT),),
            {},
            Skip.IMAGE_LEFT_OVER,
        ),
    ],
)
def test_what_keeps_an_installed_image_out_of_the_row(
    row: NodeRecord | None,
    reply: StoredReply,
    others: tuple[StoredReply, ...],
    more: dict[str, bytes],
    skip: Skip,
) -> None:
    replies = tuple(sorted((reply, *others), key=lambda item: item.stored_at))
    given = {"recorded_key": _KEY, **more}

    assert decide(row, reply, replies, now=_NOW, **given).skip is skip  # type: ignore[arg-type]


_AFTER_C: Final = datetime(2026, 12, 29, tzinfo=UTC)
_C_BUILT: Final = datetime(2026, 12, 28, 10, 54, tzinfo=UTC)


@pytest.mark.parametrize(
    ("since", "states", "counts"),
    [
        (_C_BUILT - timedelta(minutes=1), (), True),
        (_C_BUILT, (), False),
        (_AFTER_C, (), False),
        (None, (), False),
        (_AFTER_C, (_ota("rx", days=10, parts="5/277"),), True),
        (_AFTER_C, (_ota("verify", days=10),), True),
        (_AFTER_C, (_ota("ready", days=10),), True),
        # Before the other version was seen, another image, or no sign of an install.
        (_AFTER_C, (_ota("ready", days=8),), False),
        (_AFTER_C, (_ota("ready", "2.8.4.2612290000", days=10),), False),
        (_AFTER_C, (_ota("failed", days=10),), False),
        (_AFTER_C, (_ota("installed", days=10),), False),
        # Seen by the node itself later than the row, and on its way before or after that.
        (_ROW_AT, (_ver(B, days=9),), False),
        (_ROW_AT, (_ota("ready", days=9), _ver(B, days=10)), False),
        (_ROW_AT, (_ver(B, days=9), _ota("ready", days=10)), True),
        (_ROW_AT, (_ver(B, days=9, more=f"\nOTA ready {C} 277/277"),), True),
    ],
)
@pytest.mark.parametrize("by_journal", [False, True])
def test_an_image_needs_a_sign_that_it_was_installed_since(
    since: datetime | None, states: tuple[StoredReply, ...], counts: bool, by_journal: bool
) -> None:
    """The same for what is written and for what ``mesh next`` and the plans go by."""
    if by_journal and since is None:
        return
    reply = _ota("installed", days=12)
    replies = (*states, reply)
    row = _row(last_updated_ts=_ROW_AT - timedelta(days=90) if by_journal else since)
    known = {"firmware_version": (Known(since, Trust.AGGREGATOR),)} if by_journal and since else {}

    decision = decide(row, reply, replies, now=_NOW, known=known)
    runs = running_version(replies, B, since)
    website = known_from_replies((reply,), row, now=_NOW, known=known)

    assert decision.skip is (None if counts else Skip.IMAGE_IN_DOUBT)
    assert decision.changes == (Change("firmware_version", B, C),)
    assert runs.version == (C if counts else B)
    assert ("" if runs.disputed_by is None else runs.disputed_by.version) == ("" if counts else C)
    if not states:
        assert ("firmware_version" in website) is counts


def test_an_answer_from_before_the_cell_is_old_and_not_in_doubt() -> None:
    later = {"firmware_version": (Known(_ROW_AT + timedelta(days=5), Trust.AGGREGATOR),)}
    reply = _ota("installed", A, days=2)

    assert decide(_row(), reply, (reply,), now=_NOW, known=later).skip is Skip.ROW_IS_NEWER


@pytest.mark.parametrize(
    ("minutes", "skip"),
    [
        (-1, Skip.IMAGE_IN_DOUBT),
        (0, Skip.IMAGE_IN_DOUBT),
        (3, Skip.IMAGE_IN_DOUBT),
        (5, Skip.IMAGE_IN_DOUBT),
        (6, Skip.ROW_IS_NEWER),
    ],
)
def test_what_a_website_recorded_about_then_does_not_let_an_image_through(
    minutes: float, skip: Skip
) -> None:
    """The clock of a website is not this computer's, so mesh takes 5 minutes for the same time."""
    reply = _ota("installed", days=12)
    seen = Known(reply.stored_at + timedelta(minutes=minutes), Trust.AGGREGATOR)

    decision = decide(_row(), reply, (reply,), now=_NOW, known={"firmware_version": (seen,)})

    assert decision.skip is skip


def test_the_image_of_a_hub_states_nothing_it_runs() -> None:
    reply, row = _ota("installed"), _row(build_env="rak4631-ota-hub")

    decision = decide(row, reply, (reply,), now=_NOW)
    runs = running_version((reply,), B, _ROW_AT, is_hub=True)

    assert (decision.skip, decision.facts, decision.changes) == (Skip.HUB_IMAGE, {}, ())
    assert known_from_replies((reply,), row, now=_NOW) == {}
    assert (runs.version, runs.disputed_by) == (B, None)


def test_what_a_later_time_recorded_stays() -> None:
    later = {"firmware_version": (Known(_ROW_AT + timedelta(days=5), Trust.AGGREGATOR),)}

    decision = decide(_row(), _INSTALLED, (_INSTALLED,), now=_NOW, known=later)

    assert decision.skip is Skip.ROW_IS_NEWER
    assert decide_stored(_row(), (_INSTALLED,), now=_NOW, known=later).changes == ()


# --- a left-over image ------------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "expected"),
    [
        ((), False),
        ((_ota("installed", days=1),), False),
        ((_ver(B),), False),
        ((_ota("installed", days=1), _ver(B, days=2)), True),
        ((_ota("installed", days=1), _ver(C, days=2)), False),
        ((_ver(B, more=_KEPT),), True),
        # The same image came once more, or runs after all.
        ((_ver(B, more=_KEPT), _ota("ready", days=2)), False),
        ((_ver(B, more=_KEPT), _ver(C, days=2)), False),
        ((_ver(B, more=f"\nOTA installed {A} 277/277"),), False),
        ((_ver(B, more=_KEPT), _reply("what?", days=2)), True),
    ],
)
def test_when_an_installed_image_is_left_over(
    before: tuple[StoredReply, ...], expected: bool
) -> None:
    reply = _ota("installed", days=5)

    assert is_left_over(reply, (*before, reply, _ver(B, days=6))) is expected


def test_what_a_later_answer_says_does_not_make_an_earlier_image_left_over() -> None:
    assert not is_left_over(_ota("installed", days=5), (_ver(B, days=6, more=_KEPT),))


def test_a_ver_reply_from_before_the_row_does_not_count_against_an_image() -> None:
    replies = (_ver(C, days=-1), _ota("installed", B, days=2))

    found = decide_stored(_row(firmware_version=A), replies, now=_NOW)

    assert found.changes == (Change("firmware_version", A, B),)


def test_mesh_next_does_not_take_a_left_over_image_for_what_runs() -> None:
    replies = (_ver(B, more=_KEPT), _ota("installed", days=2))

    runs = running_version(replies, B, _ROW_AT + timedelta(days=1))

    assert runs.version == B
    assert runs.disputed_by is None  # ver has settled it


def test_an_older_image_left_over_is_still_told_of() -> None:
    replies = (_ver(B, more=f"\nOTA installed {A} 277/277"), _ota("installed", A, days=2))

    runs = running_version(replies, B, _ROW_AT)

    assert (runs.version, runs.disputed_by and runs.disputed_by.version) == (B, A)


# --- all stored replies together --------------------------------------------------


def test_the_newest_of_each_column_counts() -> None:
    replies = (_ver(A, days=1), _ver(B, days=2), _ota("installed", days=3), _ota("rx", days=4))
    row = _row(firmware_version=A, build_env="rak4631")

    found = decide_stored(row, replies, now=_NOW)

    assert found.replies == (replies[1], replies[2])
    assert set(found.changes) == {
        Change("firmware_version", A, C),
        Change("build_env", "rak4631", _BUILD),
    }
    assert (found.facts["firmware_version"].source, found.facts["build_env"].source) == (
        "ota reply",
        "reply",
    )
    assert found.facts["firmware_version"].at == replies[2].stored_at
    assert found.held == ()


def test_a_later_ver_reply_ends_what_ota_said() -> None:
    replies = (_ota("installed", days=1), _ver(B, days=2))

    found = decide_stored(_row(firmware_version=A), replies, now=_NOW)

    assert [change.after for change in found.changes] == [B]


def test_an_image_in_doubt_does_not_hold_back_the_ver_reply() -> None:
    replies = (_ver(C, days=1), _ota("installed", B, days=2))

    found = decide_stored(_row(), replies, now=_NOW)

    assert [change.after for change in found.changes] == [C]
    assert found.held == ((replies[1], Skip.IMAGE_IN_DOUBT),)


def test_nothing_stored_states_nothing() -> None:
    assert decide_stored(_row(), (_ota("ready"),), now=_NOW).replies == ()


def test_a_website_is_held_back_only_by_an_image_that_counts() -> None:
    def _known(*replies: StoredReply) -> set[str]:
        return set(known_from_replies(replies, _row(), now=_NOW))

    assert _known(_ota("installed")) == {"firmware_version"}
    assert _known(_ota("installed", A)) == set()
    assert _known(_ota("ready")) == set()
    assert _known(_reply(f"OTA installed {C} 277/277\nBAT 87%")) == set()
    assert _known(_ver(A)) == {"firmware_version", "build_env"}

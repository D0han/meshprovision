"""Which stored reply may update a node's row, and what it changes there."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any, Final

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.dm.autorecord import Change, Skip, decide, latest_facts_reply
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import CLOCK_SLACK_SECONDS, StoredReply
from meshprovision.learn.decide import Known, Trust
from meshprovision.nodeid import NodeId

pytestmark = pytest.mark.unit

_NODE: Final = NodeId.from_hex("deadbe01")
_THEN: Final = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
_NOW: Final = _THEN.timestamp() + 1
_KEY: Final = b"\x01" * 32
_OTHER_KEY: Final = b"\x02" * 32
_OLD: Final = "2.8.4.2612262108"
_NEW: Final = "2.8.4.2612281054"
_FW: Final = f"FW {_NEW} @b91ac37 rak4631-tiny-router"
_BL: Final = "BL 2.6.3 (0x020603) @0xf4000"


def _reply(
    *parts: str, command: DmCommand | None = DmCommand.VER, hours: float = 0, number: int = 1
) -> StoredReply:
    at = _THEN + timedelta(hours=hours)
    suffix = "" if number == 1 else f"-{number}"
    return StoredReply(
        f"deadbe01-{at:%Y%m%dT%H%M%SZ}{suffix}", _NODE, command, at, parts or (_BL, _FW)
    )


def _row(**changes: Any) -> NodeRecord:
    facts = {
        "node_id": "deadbe01",
        "firmware_version": _OLD,
        "build_env": "rak4631-tiny-router",
        "bootloader_version": "2.6.3",
        "last_updated_ts": _THEN - timedelta(days=1),
    }
    return NodeRecord(**{**facts, **changes})


def test_a_new_reply_changes_only_what_differs() -> None:
    decision = decide(_row(), _reply(), (_reply(),), now=_NOW, sender_key=_KEY, recorded_key=_KEY)

    assert decision.skip is None
    assert decision.changes == (Change("firmware_version", _OLD, _NEW),)
    assert decision.facts == {
        "firmware_version": _NEW,
        "build_env": "rak4631-tiny-router",
        "bootloader_version": "2.6.3",
    }


def test_a_fact_the_reply_does_not_state_is_left_alone() -> None:
    row = _row(bootloader_version="2.6.1")

    decision = decide(row, _reply(_FW), (), now=_NOW)

    assert [change.column for change in decision.changes] == ["firmware_version"]


def test_a_row_without_a_date_takes_any_reply() -> None:
    assert decide(_row(last_updated_ts=None), _reply(), (), now=_NOW).skip is None


@pytest.mark.parametrize(
    ("row", "reply", "others", "more", "skip"),
    [
        (_row(), _reply("FW unknown"), (), {}, Skip.NOT_READ),
        (_row(), _reply("OTA none", command=DmCommand.OTA), (), {}, Skip.NOT_READ),
        (None, _reply(), (), {}, Skip.NOT_IN_DATABASE),
        (_row(archived_at=_THEN), _reply(), (), {}, Skip.ARCHIVED),
        (_row(), _reply(), (), {"sender_key": _OTHER_KEY, "recorded_key": _KEY}, Skip.WRONG_KEY),
        (_row(), _reply(), (), {"sender_key": _KEY, "recorded_key": b""}, Skip.NO_KEY),
        (_row(), _reply(), (), {"sender_key": b"", "recorded_key": _KEY}, Skip.NO_KEY),
        (_row(), _reply(_FW, "XY 1"), (), {}, Skip.PARTLY_READ),
        (_row(), _reply(hours=1), (), {}, Skip.FUTURE_DATED),
        (_row(), _reply(hours=-1), (_reply(),), {}, Skip.NOT_NEWEST),
        (_row(last_updated_ts=_THEN), _reply(), (), {}, Skip.ROW_IS_NEWER),
        (_row(last_updated_ts=_THEN + timedelta(hours=1)), _reply(), (), {}, Skip.ROW_IS_NEWER),
    ],
)
def test_what_keeps_a_reply_out_of_the_row(
    row: NodeRecord | None,
    reply: StoredReply,
    others: tuple[StoredReply, ...],
    more: dict[str, bytes],
    skip: Skip,
) -> None:
    assert decide(row, reply, (reply, *others), now=_NOW, **more).skip is skip


def test_a_cell_recorded_from_a_later_time_keeps_its_value() -> None:
    row = _row(bootloader_version="2.6.1")
    known = {"firmware_version": (Known(_THEN + timedelta(seconds=1), Trust.AGGREGATOR),)}

    decision = decide(row, _reply(), (), now=_NOW, known=known)

    assert [change.column for change in decision.changes] == ["bootloader_version"]
    assert set(decision.settled) == {"build_env", "bootloader_version"}


def test_an_operator_may_take_a_reply_of_which_mesh_reads_only_a_part() -> None:
    reply = _reply("!ver", _FW)

    decision = decide(_row(), reply, (reply,), now=_NOW, allow_partly_read=True)

    assert (decision.skip, len(decision.changes)) == (None, 1)


def test_the_clock_may_be_a_little_ahead() -> None:
    now = _THEN.timestamp() - CLOCK_SLACK_SECONDS

    assert decide(_row(), _reply(), (), now=now).skip is None
    assert decide(_row(), _reply(), (), now=now - 1).skip is Skip.FUTURE_DATED


def test_only_a_newer_reply_that_states_the_facts_counts_as_newer() -> None:
    reply = _reply()
    others = (
        _reply(hours=0, number=2),
        _reply("OTA none", command=DmCommand.OTA, hours=0.0001),
        _reply(hours=5),  # dated in the future
    )

    assert decide(_row(), reply, (reply, *others), now=_NOW).skip is None


@pytest.mark.parametrize(
    ("change", "is_older"),
    [
        (Change("firmware_version", _NEW, _OLD), True),
        (Change("firmware_version", _OLD, _NEW), False),
        (Change("firmware_version", "", _NEW), False),
        (Change("bootloader_version", "2.6.3", "2.6.1"), False),
    ],
)
def test_only_an_older_firmware_is_flagged(change: Change, is_older: bool) -> None:
    assert change.is_older is is_older


def test_the_newest_reply_that_states_facts_is_found() -> None:
    first, second = _reply(hours=-2), _reply(hours=-1)
    later = _reply("OTA none", command=DmCommand.OTA)

    assert latest_facts_reply((first, second, later, _reply(hours=9)), now=_NOW) == second
    assert latest_facts_reply((later,), now=_NOW) is None


def test_a_message_nobody_asked_for_counts_too() -> None:
    unsolicited = dataclasses.replace(_reply(), command=None)

    assert decide(_row(), unsolicited, (), now=_NOW).skip is None

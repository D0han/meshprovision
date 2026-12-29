"""Whether a stored reply may update its node's row in the database, and what it changes there.

A reply to ``!ver`` states what a node runs: its firmware version, build and bootloader version.
:func:`decide` compares that with the row and says why nothing is to be written, if so. A row
holds what was last seen, so a reply counts only when it is newer than the row, the newest of its
kind and surely the node's own. A version older than the recorded one is no reason to leave it
out: the node says so itself.

Pure: no I/O and no clock. The caller reads and writes the database
(:mod:`meshprovision.cli.dm_record`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Protocol

from meshprovision.dm.parse import device_facts, parse_reply
from meshprovision.dm.store import until
from meshprovision.dm.versions import VersionOrder, compare_versions

if TYPE_CHECKING:
    from meshprovision.dm.store import StoredReply

__all__ = ["Change", "Decision", "Row", "Skip", "decide", "is_unproven", "latest_facts_reply"]


class Row(Protocol):
    """What of a ``NodeRecord`` counts here; this module does not know the database."""

    @property
    def is_archived(self) -> bool:
        """Whether it is archived."""

    @property
    def last_updated_ts(self) -> datetime | None:
        """When it was last updated from the device, ``None`` when that is not known."""

    def to_row(self) -> Mapping[str, str]:
        """Return its cells by column."""


class Skip(StrEnum):
    """Why a reply was not recorded, as ``--json`` names it.

    The first group is decided here, the second by whoever writes the database.
    """

    NOT_READ = "not_read"
    NOT_IN_DATABASE = "not_in_database"
    ARCHIVED = "archived"
    NO_KEY = "no_key"
    WRONG_KEY = "wrong_key"
    PARTLY_READ = "partly_read"
    FUTURE_DATED = "future_dated"
    NOT_NEWEST = "not_newest"
    ROW_IS_NEWER = "row_is_newer"

    TURNED_OFF = "turned_off"
    NO_DATABASE = "no_database"
    DATABASE_BUSY = "database_busy"
    DATABASE_ERROR = "database_error"


@dataclass(frozen=True, slots=True)
class Change:
    """One cell that a reply changes.

    Attributes:
        column: The column.
        before: What is recorded now, ``""`` for nothing.
        after: What the reply states.
    """

    column: str
    before: str
    after: str

    @property
    def is_older(self) -> bool:
        """Whether the node now runs an older firmware than the recorded one."""
        return (
            self.column == "firmware_version"
            and compare_versions(self.after, self.before) is VersionOrder.OLDER
        )


@dataclass(frozen=True, slots=True)
class Decision:
    """What to do with a reply.

    Attributes:
        facts: What it states, by column.
        changes: The cells that differ; empty also without a row to compare with.
        skip: Why it must not be written, ``None`` when it may be.
    """

    facts: Mapping[str, str] = field(default_factory=dict)
    changes: tuple[Change, ...] = ()
    skip: Skip | None = None


def latest_facts_reply(replies: Sequence[StoredReply], *, now: float) -> StoredReply | None:
    """Return the newest reply that states what the node runs, ``None`` without one.

    Args:
        replies: The stored replies of one node, the oldest first.
        now: The time, in Unix seconds. A reply dated after it does not count.
    """
    return next(
        (
            reply
            for reply in reversed(until(replies, now))
            if device_facts(parse_reply(reply.command, reply.parts))
        ),
        None,
    )


def is_unproven(reply: StoredReply, recorded_key: bytes) -> bool:
    """Whether nothing shows that a stored reply came from the node it is stored under.

    So it is for a reply that ``mesh dm listen`` received (it names no command) from a node
    without a recorded key. The key a reply came under is not stored with it, so one that came
    before the recorded key was entered or replaced cannot be told apart.

    Args:
        reply: The stored reply.
        recorded_key: The node's key in the database, ``b""`` when it has none.
    """
    return reply.command is None and not recorded_key


def decide(
    row: Row | None,
    reply: StoredReply,
    replies: Sequence[StoredReply],
    *,
    now: float,
    sender_key: bytes | None = None,
    recorded_key: bytes = b"",
    allow_partly_read: bool = False,
) -> Decision:
    """Say what a stored reply changes in its node's row, and whether it may.

    Args:
        row: The row of the node that sent it, ``None`` when it has none.
        reply: The reply.
        replies: Every stored reply of the node, the oldest first.
        now: The time, in Unix seconds.
        sender_key: The key the reply came under, ``b""`` when nothing told; ``None`` for a
            reply that a person says is the node's.
        recorded_key: The node's key in the database, ``b""`` when it has none.
        allow_partly_read: Whether a reply counts of which mesh reads only some lines.

    Returns:
        The decision. ``changes`` is filled in also when the reply must not be written.
    """
    parsed = parse_reply(reply.command, reply.parts)
    facts = device_facts(parsed)
    if not facts:
        return Decision(skip=Skip.NOT_READ)
    if row is None:
        return Decision(facts, skip=Skip.NOT_IN_DATABASE)
    cells = row.to_row()
    changes = tuple(
        Change(name, cells[name], value) for name, value in facts.items() if cells[name] != value
    )
    newest = latest_facts_reply(replies, now=now)
    skip = None
    if row.is_archived:
        skip = Skip.ARCHIVED
    elif sender_key is not None and not (sender_key and recorded_key):
        skip = Skip.NO_KEY
    elif sender_key is not None and sender_key != recorded_key:
        skip = Skip.WRONG_KEY
    elif parsed.unparsed and not allow_partly_read:
        skip = Skip.PARTLY_READ
    elif not until((reply,), now):
        skip = Skip.FUTURE_DATED
    elif newest is not None and newest.stored_at > reply.stored_at:
        skip = Skip.NOT_NEWEST
    elif row.last_updated_ts is not None and reply.stored_at <= row.last_updated_ts:
        skip = Skip.ROW_IS_NEWER
    return Decision(facts, changes, skip)

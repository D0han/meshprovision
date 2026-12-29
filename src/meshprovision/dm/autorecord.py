"""Whether a stored reply may update its node's row in the database, and what it changes there.

A reply to ``!ver`` states what a node runs: its firmware version, build and bootloader version.
:func:`decide` compares that with the row and says why nothing is to be written, if so. It adds
to the rules every source follows (:mod:`meshprovision.learn.decide`) what is special to a
reply: it must be read in full, come under the node's key and be the newest of its kind. A
version older than the recorded one is no reason to leave it out: the node says so itself.

Pure: no I/O and no clock. The caller reads and writes the database
(:mod:`meshprovision.cli.dm_record`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from meshprovision.dm.parse import device_facts, parse_reply
from meshprovision.dm.store import until
from meshprovision.learn.decide import Change, Fact, Known, Observation, Row, Skip, Trust
from meshprovision.learn.decide import decide as decide_observation

if TYPE_CHECKING:
    from meshprovision.dm.store import StoredReply

__all__ = [
    "REPLY_SOURCE",
    "Change",
    "Decision",
    "Row",
    "Skip",
    "decide",
    "is_unproven",
    "known_from_replies",
    "latest_facts_reply",
]

REPLY_SOURCE: Final[str] = "reply"
"""What the journal calls a reply of the node itself."""


@dataclass(frozen=True, slots=True)
class Decision:
    """What to do with a reply.

    Attributes:
        facts: What it states, by column.
        changes: The cells that differ; empty also without a row to compare with.
        skip: Why it must not be written, ``None`` when it may be.
        outdated: The columns left out of a reply that may be written, as something newer was
            recorded there.
    """

    facts: Mapping[str, str] = field(default_factory=dict)
    changes: tuple[Change, ...] = ()
    skip: Skip | None = None
    outdated: frozenset[str] = frozenset()

    @property
    def settled(self) -> Mapping[str, str]:
        """The facts the row has once the changes are written."""
        return {name: value for name, value in self.facts.items() if name not in self.outdated}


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


def known_from_replies(replies: Sequence[StoredReply], *, now: float) -> Mapping[str, Known]:
    """Return when the node last answered about each column, recorded or not.

    Args:
        replies: The stored replies of one node, the oldest first.
        now: The time, in Unix seconds. A reply dated after it does not count.
    """
    return {
        column: Known(reply.stored_at, Trust.DIRECT)
        for reply in until(replies, now)
        for column in device_facts(parse_reply(reply.command, reply.parts))
    }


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
    known: Mapping[str, Sequence[Known]] = MappingProxyType({}),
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
        known: What was recorded of each column by itself before, by the journal.

    Returns:
        The decision. ``changes`` is filled in also when the reply must not be written.
    """
    parsed = parse_reply(reply.command, reply.parts)
    facts = device_facts(parsed)
    if not facts:
        return Decision(skip=Skip.NOT_READ)
    newest = latest_facts_reply(replies, now=now)
    doubt = None
    if sender_key is not None and not (sender_key and recorded_key):
        doubt = Skip.NO_KEY
    elif sender_key is not None and sender_key != recorded_key:
        doubt = Skip.WRONG_KEY
    elif parsed.unparsed and not allow_partly_read:
        doubt = Skip.PARTLY_READ
    elif until((reply,), now) and newest is not None and newest.stored_at > reply.stored_at:
        doubt = Skip.NOT_NEWEST
    stated = {name: Fact(value, REPLY_SOURCE, reply.stored_at) for name, value in facts.items()}
    found = decide_observation(row, Observation(Trust.DIRECT, stated, doubt), now=now, known=known)
    if found.skip is None:
        outdated = frozenset(held.change.column for held in found.held)
        return Decision(facts, found.changes, outdated=outdated)
    return Decision(facts, tuple(held.change for held in found.held), found.skip)

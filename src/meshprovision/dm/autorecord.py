"""Whether a stored reply may update its node's row in the database, and what it changes there.

A reply to ``!ver`` states what a node runs: its firmware version, build and bootloader version.
A reply to ``!ota`` states a version too, when it calls a whole image installed; every other state
is about an image that does not run. :func:`decide` compares that with the row and says why nothing
is to be written, if so. It adds to the rules every source follows
(:mod:`meshprovision.learn.decide`) what is special to a reply: it must be read in full, come under
the node's key and be the newest of its kind.

A version in ``ver`` that is older than the recorded one is no reason to leave it out: the node
says so itself. An installed image is weaker: it stays "installed" when the node is flashed over
USB later. So it counts only when it is newer than the recorded version, not older than the last
``ver`` and not known to be left over (:func:`~meshprovision.dm.known_versions.is_left_over`).

No other reply states a fact of its sender's row: ``OK installing`` tells what was begun, the
result of a transfer is about an image, and a list of neighbours about other nodes.

Pure: no I/O and no clock. The caller reads and writes the database
(:mod:`meshprovision.cli.dm_record`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from meshprovision.dm.known_versions import installed_image, is_left_over
from meshprovision.dm.parse import device_facts, parse_reply
from meshprovision.dm.store import until
from meshprovision.dm.versions import VersionOrder, compare_versions
from meshprovision.learn.decide import Change, Fact, Known, Observation, Row, Skip, Trust
from meshprovision.learn.decide import decide as decide_observation

if TYPE_CHECKING:
    from datetime import datetime

    from meshprovision.dm.store import StoredReply

__all__ = [
    "IMAGE_DOUBTS",
    "OTA_REPLY_SOURCE",
    "REPLY_SOURCE",
    "Change",
    "Decision",
    "Row",
    "Skip",
    "StoredDecision",
    "decide",
    "decide_stored",
    "is_unproven",
    "known_from_replies",
    "latest_facts_reply",
    "source_of",
    "stated_facts",
]

REPLY_SOURCE: Final[str] = "reply"
"""What the journal calls a reply of the node to ``!ver``."""

OTA_REPLY_SOURCE: Final[str] = "ota reply"
"""What the journal calls a reply of the node to ``!ota``."""

IMAGE_DOUBTS: Final[frozenset[Skip]] = frozenset({Skip.IMAGE_LEFT_OVER, Skip.IMAGE_IN_DOUBT})
"""Why the version of an installed image may not be what the node runs."""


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


@dataclass(frozen=True, slots=True)
class StoredDecision:
    """What all the stored replies of a node together change in its row.

    Attributes:
        replies: The replies that count or say what the row has too, the newest last.
        facts: What they state, by column, the newest of each.
        changes: The cells that differ and may be written.
        held: The replies that state something else than the row and must not be written.
    """

    replies: tuple[StoredReply, ...] = ()
    facts: Mapping[str, Fact] = field(default_factory=dict)
    changes: tuple[Change, ...] = ()
    held: tuple[tuple[StoredReply, Skip], ...] = ()


def stated_facts(reply: StoredReply) -> dict[str, str]:
    """Return what a reply states about its sender that the row has a column for.

    Args:
        reply: The reply.

    Returns:
        The facts of ``ver``, or the version of the whole image that ``ota`` calls installed.
    """
    parsed = parse_reply(reply.command, reply.parts)
    if facts := device_facts(parsed):
        return facts
    image = installed_image(parsed.fields)
    return {"firmware_version": image} if image else {}


def source_of(reply: StoredReply) -> str:
    """Return what the journal calls a reply that states facts."""
    return REPLY_SOURCE if _is_ver(reply) else OTA_REPLY_SOURCE


def _is_ver(reply: StoredReply) -> bool:
    return bool(device_facts(parse_reply(reply.command, reply.parts)))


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


def known_from_replies(
    replies: Sequence[StoredReply], row: Row, *, now: float
) -> Mapping[str, Known]:
    """Return when the node last answered about each column, recorded or not.

    Args:
        replies: The stored replies of one node, the oldest first.
        row: Its row, which tells whether the image of an answer to ``!ota`` counts.
        now: The time, in Unix seconds. A reply dated after it does not count.
    """
    dated = until(replies, now)
    return {
        column: Known(reply.stored_at, Trust.DIRECT)
        for reply in dated
        for column in stated_facts(reply)
        if _is_ver(reply)
        or not (parse_reply(reply.command, reply.parts).unparsed or _image_doubt(row, reply, dated))
    }


def _image_doubt(
    row: Row | None, reply: StoredReply, replies: Sequence[StoredReply]
) -> Skip | None:
    """Return why the image a reply calls installed may not be what the node runs."""
    updated = None if row is None else row.last_updated_ts
    if updated is not None and reply.stored_at <= updated:
        return None  # the row is newer, which is the reason that counts
    image = stated_facts(reply)["firmware_version"]
    if is_left_over(reply, replies):
        return Skip.IMAGE_LEFT_OVER
    recorded = "" if row is None else row.to_row()["firmware_version"].strip()
    if recorded and recorded != image:
        is_newer = compare_versions(image, recorded) is VersionOrder.NEWER
        if not (is_newer or image.startswith(f"{recorded}.")):
            return Skip.IMAGE_IN_DOUBT
        if updated is not None and _was_installed(image, updated, replies):
            return Skip.IMAGE_IN_DOUBT  # the device was read after that, and ran another one
    ran = [
        device_facts(parsed)["firmware_version"]
        for earlier in replies
        if earlier.stored_at <= reply.stored_at
        and (updated is None or earlier.stored_at > updated)
        and device_facts(parsed := parse_reply(earlier.command, earlier.parts))
    ]
    if ran and compare_versions(image, ran[-1]) not in (VersionOrder.NEWER, VersionOrder.EQUAL):
        return Skip.IMAGE_IN_DOUBT
    return None


def _was_installed(image: str, at: datetime, replies: Sequence[StoredReply]) -> bool:
    """Whether the last word about the image a node held at a time is that it had this one."""
    states = (
        parsed.fields
        for reply in reversed(replies)
        if reply.stored_at <= at
        and "ota_state" in (parsed := parse_reply(reply.command, reply.parts)).fields
    )
    return installed_image(next(states, {})) == image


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
    facts = stated_facts(reply)
    if not facts:
        return Decision(skip=Skip.NOT_READ)
    is_ver = _is_ver(reply)
    newest = (
        latest_facts_reply(replies, now=now) if is_ver else _latest_version_reply(replies, now=now)
    )
    doubt = None
    if sender_key is not None and not (sender_key and recorded_key):
        doubt = Skip.NO_KEY
    elif sender_key is not None and sender_key != recorded_key:
        doubt = Skip.WRONG_KEY
    elif parse_reply(reply.command, reply.parts).unparsed and not allow_partly_read:
        doubt = Skip.PARTLY_READ
    elif until((reply,), now) and newest is not None and newest.stored_at > reply.stored_at:
        doubt = Skip.NOT_NEWEST
    elif not is_ver:
        doubt = _image_doubt(row, reply, replies)
    source = source_of(reply)
    stated = {name: Fact(value, source, reply.stored_at) for name, value in facts.items()}
    found = decide_observation(row, Observation(Trust.DIRECT, stated, doubt), now=now, known=known)
    if found.skip is None:
        outdated = frozenset(held.change.column for held in found.held)
        return Decision(facts, found.changes, outdated=outdated)
    return Decision(facts, tuple(held.change for held in found.held), found.skip)


def _latest_version_reply(replies: Sequence[StoredReply], *, now: float) -> StoredReply | None:
    """Return the newest reply that names a version the node runs, by ``ver`` or ``ota``."""
    return next(
        (r for r in reversed(until(replies, now)) if "firmware_version" in stated_facts(r)), None
    )


@dataclass(frozen=True, slots=True)
class _Updated:
    """A row with changes that are not written yet."""

    row: Row
    cells: Mapping[str, str]

    @property
    def is_archived(self) -> bool:
        return self.row.is_archived

    @property
    def last_updated_ts(self) -> datetime | None:
        return self.row.last_updated_ts

    def to_row(self) -> Mapping[str, str]:
        return self.cells


def decide_stored(
    row: Row,
    replies: Sequence[StoredReply],
    *,
    now: float,
    known: Mapping[str, Sequence[Known]] = MappingProxyType({}),
) -> StoredDecision:
    """Say what the stored replies of a node change in its row: of each column the newest.

    That is the newest answer to ``!ver``, and one to ``!ota`` after it that names the installed
    image. Goes by what a person asked for, so a reply counts of which mesh reads only some lines.

    Args:
        row: The row.
        replies: Every stored reply of the node, the oldest first.
        now: The time, in Unix seconds.
        known: What was recorded of each column by itself before, by the journal.
    """
    ver, last = latest_facts_reply(replies, now=now), _latest_version_reply(replies, now=now)
    chosen = [reply for reply in dict.fromkeys((ver, last)) if reply is not None]
    before = row.to_row()
    after = _Updated(row, before)
    counted: list[StoredReply] = []
    facts: dict[str, Fact] = {}
    held: list[tuple[StoredReply, Skip]] = []
    for reply in chosen:
        decision = decide(after, reply, replies, now=now, allow_partly_read=True, known=known)
        if decision.skip is not None and decision.changes:
            held.append((reply, decision.skip))
            continue
        counted.append(reply)  # also one that must not be written, when the row says the same
        source = source_of(reply)
        facts |= {n: Fact(v, source, reply.stored_at) for n, v in decision.settled.items()}
        after = _Updated(row, {**after.cells, **{c.column: c.after for c in decision.changes}})
    changes = tuple(
        Change(column, before[column], after.cells[column])
        for column in facts
        if before[column] != after.cells[column]
    )
    return StoredDecision(tuple(counted), facts, changes, tuple(held))

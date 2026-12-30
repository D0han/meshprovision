"""Writes what a node answered to ``mesh probe`` to its database row, and says so.

Runs once the gateway is disconnected. What may be written is decided in
:mod:`meshprovision.probe.record`, for the answer to ``!ver`` in :mod:`meshprovision.dm.autorecord`;
:mod:`meshprovision.cli.recording` writes it, judged again under the lock. What keeps the database
from being written, a locked or broken one included, is said and is no error.

A public key is only ever filed where the database has none at all, and never where that would
make the node an admin of another one: a template or a row that names it as an admin does so by the
reference, which has no key until then.
Names no transport and no send API (``tests/unit/test_readonly_probe_boundary.py``).
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from meshprovision.cli.recording import (
    LABELS,
    Judged,
    Outcome,
    print_changes,
    record_observations,
    row_name,
)
from meshprovision.crypto.redact import fingerprint
from meshprovision.dm.autorecord import decide as decide_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.learn.decide import KEY_COLUMN, Change, Fact, Known, Skip, Trust
from meshprovision.learn.journal import database_name, known_by_column, read_entries
from meshprovision.probe.record import (
    SOURCE,
    KeyDoubt,
    LeftOut,
    NotTaken,
    Reason,
    decide_probe,
    first_key,
    identity_doubt,
    named_key,
)
from meshprovision.remote.probe_plan import ProbeKind
from meshprovision.status.timefmt import isoformat_z
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.dm.store import StoredReply
    from meshprovision.nodeid import NodeId
    from meshprovision.probe.collect import ProbeResult

__all__ = [
    "NAMES_ONCE",
    "Answered",
    "ProbeRecorded",
    "owners_by_key",
    "record_probes",
    "say_recorded",
]

_WHY: Final[Mapping[Reason, str]] = {
    LeftOut.NOT_VALID: (
        "no valid value: a name has at most 4 or 24 bytes and no control or invisible characters"
    ),
    LeftOut.COARSER: (
        "the node rounds its position, and the more exact one on record lies within that or is "
        "the later one"
    ),
    LeftOut.TOO_COARSE: "the node rounds its position to more than 20 km",
    LeftOut.KEY_NOT_CONFIRMED: "the gateway did not have the same key before the probe",
    LeftOut.KEY_IN_USE: "the Keys sheet has that key, or a private key of this node, already",
    LeftOut.KEY_IS_WEAK: "the key is weak or known to others",
    LeftOut.KEY_OF_ADMIN: "the node is named as an admin, and the key would get it that right",
    Skip.CHANGED_SINCE: "the cell was changed while the node was asked",
    Skip.ROW_IS_NEWER: "the row was updated later than that was so",
    Skip.FUTURE_DATED: "the answer is dated in the future: is the clock right?",
    Skip.PARTLY_READ: "mesh cannot read all of the answer to !ver",
    Skip.NOT_NEWEST: "a newer answer to !ver is stored",
}
_ABOUT_KEY: Final[frozenset[Reason]] = frozenset(
    {
        LeftOut.KEY_NOT_CONFIRMED,
        LeftOut.KEY_IN_USE,
        LeftOut.KEY_IS_WEAK,
        LeftOut.KEY_OF_ADMIN,
    }
)
_WHY_NOTHING: Final[Mapping[Skip, str]] = {
    Skip.TURNED_OFF: "--no-record",
    Skip.DATABASE_BUSY: "database busy",
    Skip.NO_DATABASE: "there is no database any more",
    Skip.NOT_IN_DATABASE: "the node is not in the database any more",
    Skip.ARCHIVED: "the node is archived",
}
_ANSWERED_ONCE: Final[frozenset[Skip]] = frozenset(
    {Skip.TURNED_OFF, Skip.DATABASE_BUSY, Skip.DATABASE_ERROR, Skip.NO_DATABASE}
)
NAMES_ONCE: Final[str] = (
    "A node sends its node info to the same asker at most once in 12 hours, so another probe may "
    "bring no names, hardware or role before that: type those you want to keep into the database. "
    "It sends its position again after 3 minutes."
)
_WHY_DOUBT: Final[Mapping[KeyDoubt, str]] = {
    KeyDoubt.OTHER_KEY: "key conflict",
    KeyDoubt.CHANGED_MEANWHILE: "the recorded key was changed while the node was asked",
    KeyDoubt.KEY_OF_ANOTHER_NODE: "key conflict",
    KeyDoubt.GATEWAY_DISAGREES: "key conflict",
}


@dataclass(frozen=True, slots=True)
class Answered:
    """What a probe brought, and what it was judged by.

    Attributes:
        result: The answers.
        row: The node's row when it was asked.
        asked_key: The recorded key then, empty without one.
        gateway_key: The key the gateway held for the node before the probe.
        version: The stored answer to ``!ver``, if there is one.
        admins: The admins the template names.
        owners: The other nodes with a recorded key when it was asked, by that key.
    """

    result: ProbeResult
    row: NodeRecord
    asked_key: bytes = field(repr=False)
    gateway_key: bytes = field(repr=False)
    version: StoredReply | None
    admins: tuple[str, ...]
    owners: Mapping[bytes, NodeId] = field(repr=False)

    @property
    def doubt(self) -> KeyDoubt | None:
        """What spoke against the node's identity already when it was asked."""
        return identity_doubt(
            self.result,
            asked_key=self.asked_key,
            recorded_key=self.asked_key,
            gateway_key=self.gateway_key,
            keys_of_others=self.owners,
        )


@dataclass(frozen=True, slots=True)
class ProbeRecorded:
    """What came of it.

    Attributes:
        judged: What was written, ``None`` when nothing was.
        after: The row as it is now, then.
        left_out: What differs and was left out by itself.
        skip: What kept everything from being written, ``None`` when nothing did.
        why: The same in words.
        doubt: What speaks against the node's identity.
        owner: Another node that has the named key on record, then.
    """

    judged: Judged | None = None
    after: NodeRecord | None = None
    left_out: tuple[NotTaken, ...] = ()
    skip: Skip | None = None
    why: str = ""
    doubt: KeyDoubt | None = None
    owner: NodeId | None = None

    @property
    def is_conflict(self) -> bool:
        """Whether two devices may be using the node's id."""
        return self.doubt is not None and self.doubt.is_conflict

    @property
    def has_version(self) -> bool:
        """Whether what the node runs is on record now, or was before."""
        is_out = any(found.change.column == "firmware_version" for found in self.left_out)
        return self.skip is None and not is_out

    def to_json_dict(self) -> dict[str, object]:
        """Render the keys it adds to the ``--json`` document."""
        judged = self.judged
        return {
            "recorded": []
            if judged is None
            else [_change_json(judged, change) for change in judged.noted],
            "not_recorded": None if self.skip is None else self.skip.value,
            "left_out": [
                {
                    "column": found.change.column,
                    "recorded": found.change.before,
                    "answered": found.change.after,
                    "reason": found.reason.value,
                }
                for found in self.left_out
            ],
        }


def _change_json(judged: Judged, change: Change) -> dict[str, object]:
    fact = judged.facts[change.column]
    return {
        "node_id": judged.row.node_id,
        "column": change.column,
        "before": change.before,
        "after": change.after,
        "is_older": change.is_older,
        "source": fact.source,
        "observed_at": isoformat_z(fact.at),
        "trust": fact.proof or None,
    }


@dataclass(slots=True)
class _Judge:
    """Judges the answers against the row of an open database, and keeps the last judgement."""

    answered: Answered
    cache_dir: Path
    database: str
    left_out: tuple[NotTaken, ...] = ()
    skip: Skip | None = None
    why: str = ""
    doubt: KeyDoubt | None = None
    owner: NodeId | None = None

    def judge(self, db: DbSession, filed: Mapping[bytes, NodeId]) -> tuple[Judged, ...]:
        """Judge the answers; ``filed`` has the keys the nodes judged before get in this save."""
        asked = self.answered
        self.left_out, self.skip, self.why, self.doubt, self.owner = (), None, "", None, None
        row = db.nodes.find(asked.row.node)
        if row is None or row.is_archived:
            self.skip = Skip.NOT_IN_DATABASE if row is None else Skip.ARCHIVED
            self.why = _WHY_NOTHING[self.skip]
            return ()
        keys = db.keys.public_key_map()
        recorded_key = keys.get(row.public_key_ref, b"")
        owners = {**filed, **owners_by_key(db.nodes.all(), keys, row.node)}
        doubt = self.doubt = identity_doubt(
            asked.result,
            asked_key=asked.asked_key,
            recorded_key=recorded_key,
            gateway_key=asked.gateway_key,
            keys_of_others=owners,
        )
        if doubt is not None:
            self.owner = owners.get(named_key(asked.result))
            self.skip, self.why = Skip.WRONG_KEY, _WHY_DOUBT[doubt]
            return ()
        return (self._of_row(db, row, recorded_key),)

    def _of_row(self, db: DbSession, row: NodeRecord, recorded_key: bytes) -> Judged:
        asked, now = self.answered, time.time()
        known = known_by_column(read_entries(self.cache_dir, self.database), row.node_id)
        found = decide_probe(row, asked.result, asked.row.to_row(), now=now, known=known)
        version, version_out, is_read = self._version(row, recorded_key, known, now)
        key, key_out = self._first_key(db, row, recorded_key)
        self.left_out = (*found.left_out, *version_out, *key_out)
        return Judged(
            row,
            Trust.DIRECT,
            {**found.facts, **version, **({KEY_COLUMN: self._key_fact(row, now)} if key else {})},
            (*found.changes, *_changes(row, version)),
            first_key=key,
            is_read=is_read,
        )

    def _version(
        self,
        row: NodeRecord,
        recorded_key: bytes,
        known: Mapping[str, Sequence[Known]],
        now: float,
    ) -> tuple[dict[str, Fact], list[NotTaken], bool]:
        """Judge the answer to ``!ver``: what to write, what to leave out, whether it counts."""
        reply = self.answered.version
        if reply is None:
            return {}, [], False
        found = decide_reply(
            row,
            reply,
            ReplyStore(self.cache_dir / REPLIES_DIRNAME).of_node(row.node).replies,
            now=now,
            sender_key=self.answered.asked_key,
            recorded_key=recorded_key,
            known=known,
        )
        cells, before = row.to_row(), self.answered.row.to_row()
        facts: dict[str, Fact] = {}
        left_out: list[NotTaken] = []
        for column, value in found.facts.items():
            reason = found.skip or (Skip.ROW_IS_NEWER if column in found.outdated else None)
            if reason is None and cells[column] != before[column]:
                reason = Skip.CHANGED_SINCE
            if reason is None:
                facts[column] = Fact(value, SOURCE, reply.stored_at, proof="key")
            elif cells[column] != value:
                left_out.append(NotTaken(Change(column, cells[column], value), reason))
        return facts, left_out, "firmware_version" in facts

    def _first_key(
        self, db: DbSession, row: NodeRecord, recorded_key: bytes
    ) -> tuple[bytes, list[NotTaken]]:
        """Return the key to file for a node without one, or why the named one is not filed."""
        asked = self.answered
        key, reason = first_key(
            asked.result, recorded_key=recorded_key, gateway_key=asked.gateway_key
        )
        if key and reason is None:
            reason = _against_key(db, row, key, asked.admins)
        if reason is None:
            return key, []
        return b"", [NotTaken(Change(KEY_COLUMN, "", fingerprint(key)), reason)]

    def _key_fact(self, row: NodeRecord, now: float) -> Fact:
        reply = self.answered.result.reply(ProbeKind.NODE_INFO)
        at = now if reply is None or reply.at is None else reply.at
        proof = "" if reply is None or reply.trust is None else reply.trust.value
        return Fact(row.public_key_ref, SOURCE, datetime.fromtimestamp(at, tz=UTC), proof=proof)


def _changes(row: NodeRecord, facts: Mapping[str, Fact]) -> tuple[Change, ...]:
    cells = row.to_row()
    return tuple(
        Change(column, cells[column], fact.value)
        for column, fact in facts.items()
        if cells[column] != fact.value
    )


def owners_by_key(
    rows: Sequence[NodeRecord], keys: Mapping[str, bytes], node: NodeId
) -> dict[bytes, NodeId]:
    """Return which other node has each recorded key as its own; a label's key is nobody's.

    Args:
        rows: Every row.
        keys: The recorded public keys, by ref.
        node: The node to leave out.
    """
    return {
        keys[row.public_key_ref]: row.node
        for row in rows
        if row.node != node and row.public_key_ref in keys
    }


def _against_key(
    db: DbSession, row: NodeRecord, key: bytes, admins: Sequence[str]
) -> LeftOut | None:
    """Return why a first key must not be filed as the node's own."""
    rows = db.nodes.all()
    if (
        row.node_id in {name.strip().lower() for name in admins}
        or any(row.public_key_ref in other.authorized_admin_keys for other in rows)
        or any(key in other.unregistered_admin_key_materials() for other in rows)
    ):
        return LeftOut.KEY_OF_ADMIN
    refs = (row.public_key_ref, row.private_key_ref)
    is_known = key in db.keys.public_key_map().values()
    if is_known or any(db.keys.find(ref) is not None for ref in refs):
        return LeftOut.KEY_IN_USE
    return None


def record_probes(
    ctx: CliContext, probes: Sequence[Answered], *, is_on: bool
) -> tuple[ProbeRecorded, ...]:
    """Write what the answers prove to the nodes' rows, all in one save.

    Args:
        ctx: The shared CLI context.
        probes: What the probe of each node brought.
        is_on: Whether to write at all, from ``--record``/``--no-record``.

    Returns:
        What came of each, in the same order; never an error.

    Raises:
        KeyboardInterrupt: On Ctrl-C, or on a signal that counts as one.
    """
    known = [_without_the_database(answered, is_on=is_on) for answered in probes]
    if all(found is not None for found in known):
        return tuple(found for found in known if found is not None)
    cache_dir = ctx.trusted_cache_dir(create=False)
    database = database_name(ctx.settings.db_path)
    judges = [_Judge(answered, cache_dir, database) for answered in probes]
    open_ones = [judge for judge, found in zip(judges, known, strict=True) if found is None]

    def judge_all(db: DbSession) -> tuple[Judged, ...]:
        filed: dict[bytes, NodeId] = {}
        judged: list[Judged] = []
        for judge in open_ones:
            for one in judge.judge(db, filed):
                judged.append(one)
                if one.first_key:
                    filed[one.first_key] = one.row.node
        return tuple(judged)

    outcome = record_observations(ctx, cache_dir, judge_all)
    return tuple(
        found or _recorded(judge, outcome) for judge, found in zip(judges, known, strict=True)
    )


def _without_the_database(answered: Answered, *, is_on: bool) -> ProbeRecorded | None:
    """Return what comes of a probe that writes nothing, ``None`` when the row decides."""
    if (doubt := answered.doubt) is not None:
        owner = answered.owners.get(named_key(answered.result))
        return ProbeRecorded(skip=Skip.WRONG_KEY, why=_WHY_DOUBT[doubt], doubt=doubt, owner=owner)
    if not answered.result.has_answer:
        return ProbeRecorded()
    if not is_on:
        return ProbeRecorded(skip=Skip.TURNED_OFF, why=_WHY_NOTHING[Skip.TURNED_OFF])
    return None


def _recorded(judge: _Judge, outcome: Outcome) -> ProbeRecorded:
    if outcome.skip is not None:
        why = outcome.why or _WHY_NOTHING.get(outcome.skip, outcome.skip.value)
        return ProbeRecorded(skip=outcome.skip, why=why)
    node = judge.answered.row.node
    judged, after = next(
        (pair for pair in outcome.written if pair[0].row.node == node), (None, None)
    )
    return ProbeRecorded(
        judged, after, judge.left_out, judge.skip, judge.why, judge.doubt, judge.owner
    )


def say_recorded(
    ctx: CliContext, recorded: ProbeRecorded, row: NodeRecord, *, has_names: bool
) -> None:
    """Print a line for each cell that was written, and for what was not and why.

    Args:
        ctx: The shared CLI context.
        recorded: What came of it.
        row: The node's row when it was asked.
        has_names: Whether the node sent its node info, and that differs from the row.
    """
    judged, after = recorded.judged, recorded.after
    if judged is not None and after is not None:
        print_changes(ctx, "recorded", judged.row, after, judged.noted, facts=judged.facts)
    reasons = dict.fromkeys(found.reason for found in recorded.left_out)
    for reason in reasons:
        cells = ", ".join(
            f"{LABELS[found.change.column]} {found.change.before or '(empty)'} -> "
            f"{found.change.after}"
            for found in recorded.left_out
            if found.reason is reason
        )
        why = _WHY.get(reason, reason.value)
        if reason in _ABOUT_KEY:
            why = f"first key seen, but {why}; to record it, connect to the node: `mesh adopt`"
        ctx.info(f"not recorded: {row_name(row)} {terminal_safe(cells)}: {why}")
    if recorded.skip is not None:
        say = ctx.info if recorded.skip is Skip.TURNED_OFF else ctx.warn
        say(f"not recorded ({terminal_safe(recorded.why)})")
        if recorded.skip in _ANSWERED_ONCE and has_names:
            ctx.info(NAMES_ONCE)

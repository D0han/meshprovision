"""Records what the websites, or a connected device, said of our nodes.

``mesh status``, ``mesh health`` and ``mesh network`` hand the observations they fetched anyway
to :class:`SourceLearner`; nothing is asked for this. ``mesh db scan`` hands over what is in the
node list of a device. Which facts may go to the database is
decided in :mod:`meshprovision.learn`, and :mod:`meshprovision.cli.recording` writes them. Names,
role and region are only compared: a difference is counted in one line, listed in ``--json`` and
kept in the journal for ``mesh db learned --differs``.

It never fails the command and never changes its exit code: what keeps the database from being
written is one line. The commands stay read-only toward every device.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import click

from meshprovision.cli.recording import (
    Judged,
    Outcome,
    has_database,
    print_changes,
    record_observations,
    row_name,
)
from meshprovision.dm.autorecord import known_from_replies
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import MeshprovisionError
from meshprovision.health.keys import heard_with_other_key
from meshprovision.learn.agreed import Agreed, read_agreed, remember_agreed
from meshprovision.learn.decide import (
    RECORDABLE,
    Change,
    Held,
    Known,
    Skip,
    Trust,
    decide,
    says_the_same,
)
from meshprovision.learn.journal import (
    Entry,
    EntryKind,
    append_entries,
    database_name,
    known_by_column,
    open_differences,
    read_entries,
)
from meshprovision.learn.looked import note_look
from meshprovision.learn.sources import compared_cell, name_differences, newest_facts
from meshprovision.status.timefmt import isoformat_z
from meshprovision.termsafe import json_dumps_safe, terminal_safe

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.datasources.models import NodeObservation
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.learn.decide import Fact, Observation
    from meshprovision.nodeid import NodeId

__all__ = ["Learned", "SourceLearner", "changes_json", "source_record_option"]

source_record_option: Final = click.option(
    "--record/--no-record",
    "record",
    default=None,
    help=(
        "Whether a newer firmware version from the sources, or a hardware model where none is "
        "recorded, goes to the node's database row. It does by default; "
        "MESHPROVISION_NO_AUTO_RECORD=1 turns that off."
    ),
)
"""The shared option; the command receives ``None`` when neither is given."""

_REPORTED: Final[frozenset[Skip]] = frozenset(
    {
        Skip.DIRECT_IS_NEWER,
        Skip.NOT_DATED,
        Skip.WRONG_KEY,
        Skip.MODEL_IS_RECORDED,
        Skip.CHANGED_SINCE,
    }
)
"""Why a value is left out that is still worth a look; any other is simply out of date."""


_KEPT_FROM: Final[Mapping[Skip, str]] = {
    Skip.DATABASE_BUSY: "database busy",
    Skip.DATABASE_OPEN: "open in LibreOffice",
}


@dataclass(frozen=True, slots=True)
class _Seen:
    """One node's observation, judged.

    Attributes:
        judged: What to write.
        differs: What differs and is not written.
        columns: Every column a source said something about.
    """

    judged: Judged
    differs: tuple[Held | Change, ...]
    columns: frozenset[str]


@dataclass(frozen=True, slots=True)
class Learned:
    """What a command recorded of what the sources said.

    Attributes:
        outcome: What was written, or what kept it from being written.
        differs: The nodes with differences that are only reported; ``None`` when nothing was
            compared (no source was asked, or it is turned off).
        new_differs: Whether the journal did not have one of them before.
        would_record: What would be written, when it was only to be looked at.
    """

    outcome: Outcome = field(default_factory=Outcome)
    differs: tuple[_Seen, ...] | None = None
    new_differs: bool = False
    would_record: tuple[Judged, ...] = ()

    @property
    def has_recorded(self) -> bool:
        """Whether a row was changed."""
        return bool(self.outcome.written)

    def differences(self) -> Iterator[tuple[str, Change]]:
        """Return each difference that is only reported, after its node's hex digits."""
        for seen in self.differs or ():
            for found in seen.differs:
                yield seen.judged.row.node_id, _split(found)[0]

    def to_json_dict(self) -> dict[str, object]:
        """Render the keys it adds to a command's ``--json`` document."""
        return {
            "recorded": changes_json([judged for judged, _ in self.outcome.written]),
            "not_recorded": None if self.outcome.skip is None else self.outcome.skip.value,
            "differs": None
            if self.differs is None
            else [
                {
                    "node_id": seen.judged.row.node_id,
                    "column": change.column,
                    "recorded": change.before,
                    "observed": change.after,
                    "reason": None if reason is None else reason.value,
                    **_said_json(seen.judged.facts[change.column]),
                }
                for seen in self.differs
                for change, reason in map(_split, seen.differs)
            ],
        }

    def add_to(self, document: Mapping[str, object]) -> str:
        """Return a command's ``--json`` document with these keys after its own, as text."""
        return json_dumps_safe({**document, **self.to_json_dict()}, indent=2)


class SourceLearner:
    """Records what one command's observations say, once per report it shows."""

    def __init__(self, ctx: CliContext, record: bool | None) -> None:
        """Take the option and the setting together.

        Args:
            ctx: The shared CLI context.
            record: From ``--record``/``--no-record``, ``None`` without either.
        """
        self._ctx = ctx
        self._is_on = not ctx.settings.no_auto_record if record is None else record
        self._told: object = None

    @property
    def is_on(self) -> bool:
        """Whether it records."""
        return self._is_on

    def learn(
        self,
        observations: Iterable[NodeObservation],
        rows: Mapping[NodeId, NodeRecord] | None = None,
    ) -> Learned:
        """Record what the sources said; to be called after all the network work.

        Args:
            observations: What they said, of any node.
            rows: The rows the command has read already, if it has them.

        Returns:
            What came of it; never an error.
        """
        if not self._is_on:
            return Learned(Outcome(skip=Skip.TURNED_OFF))
        by_node: dict[NodeId, list[NodeObservation]] = {}
        for observation in observations:
            by_node.setdefault(observation.node_id, []).append(observation)
        if not by_node:
            return Learned()
        now = time.time()
        facts = {node: newest_facts(found, now=now) for node, found in by_node.items()}
        return self.learn_facts(facts, rows, now=now)

    def learn_facts(
        self,
        facts: Mapping[NodeId, Observation],
        rows: Mapping[NodeId, NodeRecord] | None,
        *,
        now: float,
        look_only: bool = False,
    ) -> Learned:
        """Record facts that are put together already.

        Args:
            facts: What was observed, by node.
            rows: The rows the command has read already, if it has them.
            now: The time, in Unix seconds.
            look_only: Whether to write nothing at all, neither the database nor the journal,
                and only say what would be done.

        Returns:
            What came of it; never an error.
        """
        try:
            return self._learn(facts, rows, now, look_only=look_only)
        except (MeshprovisionError, OSError, ValueError) as exc:
            return Learned(Outcome(skip=Skip.DATABASE_ERROR, why=str(exc)))

    def _learn(
        self,
        facts: Mapping[NodeId, Observation],
        rows: Mapping[NodeId, NodeRecord] | None,
        now: float,
        *,
        look_only: bool,
    ) -> Learned:
        cache_dir = self._ctx.trusted_cache_dir(create=False)
        if rows is None:
            if not has_database(self._ctx):
                return Learned(Outcome(skip=Skip.NO_DATABASE))
            with self._ctx.open_database(refresh_copy=False, is_quiet=True) as db:
                rows = {row.node: row for row in db.nodes.all()}
        database = database_name(self._ctx.settings.db_path)
        judge = _Judge(cache_dir, database, facts, now)
        judge.read_again()
        looked = judge.of(rows)
        if any(seen.judged.changes and seen.judged.trust is Trust.AGGREGATOR for seen in looked):
            # Rare, and it reads the stored keys and the database: only when it matters.
            judge.other_keys = heard_with_other_key(self._ctx.settings, now=now)
            looked = judge.of(rows)

        differs = tuple(seen for seen in looked if seen.differs)
        if look_only:
            would = tuple(seen.judged for seen in looked if seen.judged.changes)
            skip = None if self._is_on else Skip.TURNED_OFF
            return Learned(Outcome(skip=skip), differs, would_record=would)

        def again(db: DbSession) -> Sequence[Judged]:
            nonlocal looked
            judge.read_again()  # another run may have recorded something meanwhile
            looked = judge.of({row.node: row for row in db.nodes.all()})
            return [seen.judged for seen in looked]

        first = [seen.judged for seen in looked]
        outcome = record_observations(self._ctx, cache_dir, again, first=first, leave_if_open=True)
        remember_agreed(cache_dir, database, _agreements(looked, outcome))
        differs = tuple(seen for seen in looked if seen.differs)
        notes = _notes(looked, open_differences(judge.entries), database)
        append_entries(cache_dir, notes)
        note_look(cache_dir, database, datetime.fromtimestamp(now, tz=UTC))
        is_new = any(note.kind is EntryKind.DIFFERS for note in notes)
        return Learned(outcome, differs, is_new)

    def say(self, learned: Learned, *, json_output: bool = False) -> None:
        """Print a line for each change, for what kept one out, and for the differences.

        Args:
            learned: What came of it.
            json_output: Whether the document has the differences already.
        """
        outcome = learned.outcome
        for judged, after in outcome.written:
            print_changes(
                self._ctx, "recorded", judged.row, after, judged.changes, facts=judged.facts
            )
        if outcome.skip in (Skip.DATABASE_BUSY, Skip.DATABASE_OPEN, Skip.DATABASE_ERROR):
            why = _KEPT_FROM.get(outcome.skip, outcome.why)
            self._ctx.warn(f"not recorded ({terminal_safe(why)})")
        if json_output or not learned.differs:
            return
        told = tuple((seen.judged.row.node_id, seen.differs) for seen in learned.differs)
        if told != self._told:  # once, not on every poll of --watch
            self._told = told
            self._ctx.info(_differ_line(learned.differs))


@dataclass(slots=True)
class _Judge:
    """Judges every observed node against its row.

    Attributes:
        cache_dir: The cache directory, for the stored replies.
        database: How the journal names the database.
        facts: What the sources said, by node.
        now: The time, in Unix seconds.
        entries: The journal of this database.
        agreed: Where the sources and the database last agreed, by node and column.
        other_keys: When a node was last heard with a key that is not its own, by hex id.
    """

    cache_dir: Path
    database: str
    facts: Mapping[NodeId, Observation]
    now: float
    entries: Sequence[Entry] = ()
    agreed: Mapping[tuple[str, str], Agreed] = field(default_factory=dict)
    other_keys: Mapping[str, float] = field(default_factory=dict)

    def read_again(self) -> None:
        """Read what mesh noted, by this run or another."""
        self.entries = read_entries(self.cache_dir, self.database)
        self.agreed = read_agreed(self.cache_dir, self.database)

    def of(self, rows: Mapping[NodeId, NodeRecord]) -> list[_Seen]:
        """Judge the nodes that have a row and are not archived."""
        return [
            self._one(rows[node], observation)
            for node, observation in self.facts.items()
            if node in rows and not rows[node].is_archived
        ]

    def _one(self, row: NodeRecord, observation: Observation) -> _Seen:
        from_journal = known_by_column(self.entries, row.node_id)
        agreed = {
            column: found.value
            for (node, column), found in self.agreed.items()
            if node == row.node_id
        }
        decision = decide(row, observation, now=self.now, known=from_journal)
        if decision.changes or decision.held:
            # The replies are many files: read only for a node that differs at all.
            replies = ReplyStore(self.cache_dir / REPLIES_DIRNAME).of_node(row.node).replies
            answers = known_from_replies(replies, row, now=self.now, known=from_journal)
            known: dict[str, tuple[Known, ...]] = {
                column: (
                    *from_journal.get(column, ()),
                    *((answers[column],) if column in answers else ()),
                )
                for column in {*from_journal, *answers}
            }
            decision = decide(row, observation, now=self.now, known=known, agreed=agreed)
        changes = decision.changes
        held = [found for found in decision.held if found.skip in _REPORTED]
        if changes and self._has_other_key(row):
            held += [Held(change, Skip.WRONG_KEY) for change in changes]
            changes = ()
        named = [
            Change(found.column, found.recorded, found.fact.value)
            for found in name_differences(row, observation)
        ]
        return _Seen(
            Judged(row, observation.trust, observation.facts, changes),
            (*held, *named),
            frozenset(observation.facts),
        )

    def _has_other_key(self, row: NodeRecord) -> bool:
        heard = self.other_keys.get(row.node_id)
        updated = row.last_updated_ts
        return heard is not None and (updated is None or heard > updated.timestamp())


def _agreements(looked: Sequence[_Seen], outcome: Outcome) -> dict[tuple[str, str], Agreed]:
    """Return what the sources say and the rows have too, now that they were written."""
    after = {row.node_id: row for _, row in outcome.written}
    found: dict[tuple[str, str], Agreed] = {}
    for seen in looked:
        row = after.get(seen.judged.row.node_id, seen.judged.row)
        cells = row.to_row()
        if seen.judged.trust is Trust.DIRECT:
            continue  # the node's own word is not held against the cell later
        for column, fact in seen.judged.facts.items():
            if column in RECORDABLE and says_the_same(cells[column], fact.value, seen.judged.trust):
                at = fact.at if fact.is_dated else None
                found[row.node_id, column] = Agreed(fact.value, at)
    return found


def _split(found: Held | Change) -> tuple[Change, Skip | None]:
    return (found.change, found.skip) if isinstance(found, Held) else (found, None)


def changes_json(found: Iterable[Judged]) -> list[dict[str, object]]:
    """Render the cells that were, or would be, written.

    Args:
        found: What was judged.
    """
    return [
        {
            "node_id": judged.row.node_id,
            "column": change.column,
            "before": change.before,
            "after": change.after,
            "is_older": change.is_older,
            **_said_json(judged.facts[change.column]),
        }
        for judged in found
        for change in judged.changes
    ]


def _said_json(fact: Fact) -> dict[str, object]:
    return {"source": fact.source, "observed_at": isoformat_z(fact.at)}


def _differ_line(differs: Sequence[_Seen]) -> str:
    sources = sorted(
        {
            seen.judged.facts[_split(found)[0].column].source
            for seen in differs
            for found in seen.differs
        }
    )
    count = len(differs)
    nodes = "1 node differs" if count == 1 else f"{count} nodes differ"
    return f"{nodes} from {' and '.join(sources)}: see `mesh db learned --differs`"


def _is_said_later(entry: Entry, fact: Fact, trust: Trust) -> bool:
    """Whether a source nearer to the node said what differs after this one said what agrees."""
    return entry.trust > trust and fact.at <= entry.observed_at


def _notes(
    looked: Sequence[_Seen], still_open: Mapping[tuple[str, str], Entry], database: str
) -> list[Entry]:
    """Return what the journal does not say yet about the differences: new, changed or ended."""
    now = datetime.now(tz=UTC)
    notes: list[Entry] = []
    for seen in looked:
        row, facts = seen.judged.row, seen.judged.facts
        differs = {change.column: (change, why) for change, why in map(_split, seen.differs)}
        written = {change.column for change in seen.judged.changes}
        for column in sorted(seen.columns - written):
            entry = still_open.get((row.node_id, column))
            change, why = differs.get(column, (None, None))
            if change is None and (
                entry is None or _is_said_later(entry, facts[column], seen.judged.trust)
            ):
                continue
            if (
                change is not None
                and entry is not None
                and (entry.before, entry.after, entry.reason) == (change.before, change.after, why)
            ):
                continue
            kind = EntryKind.AGREES if change is None else EntryKind.DIFFERS
            recorded = compared_cell(row, column) if change is None else change.before
            fact = facts[column]
            notes.append(
                Entry(
                    kind,
                    now,
                    database,
                    row.node_id,
                    row_name(row),
                    column,
                    recorded,
                    fact.value,
                    fact.source,
                    seen.judged.trust,
                    fact.at,
                    why,
                )
            )
    return notes

"""Writes to the database what mesh observed by itself, for every source; the one place that does.

:func:`record_observations` takes the observations judged by :mod:`meshprovision.learn.decide`.
The file is read first, without a lock, and only when something is to change opened again to
write, under the lock and judged anew. So the lock is held for one save, once per command, and
after all the network work. It is the usual opening of the database, with its checks, backup and
known-good copy. What keeps it from being written, a locked or broken database included, is an
:class:`Outcome` and never an exception.

``last_updated_ts`` is not touched, as nobody read the device's settings, except when a node told
``mesh probe`` what it runs. What was written goes to the journal
(:mod:`meshprovision.learn.journal`), without any key.
Names no transport and no send API (``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from meshprovision.cli.db_discard import discarded_json
from meshprovision.coordinates import rounding_text
from meshprovision.db.schema import KeyOrigin, KeyType, ManagementMode
from meshprovision.errors import DatabaseLockedError, MeshprovisionError
from meshprovision.learn.decide import KEY_COLUMN, PROOFS, Change, Fact, Skip, Trust
from meshprovision.learn.journal import Entry, EntryKind, append_entries, database_name
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.cli.db_discard import DiscardedContent
    from meshprovision.db.nodes import NodeRecord

__all__ = [
    "LABELS",
    "LOCK_SECONDS",
    "Judged",
    "Outcome",
    "Recorded",
    "exactness",
    "has_database",
    "print_changes",
    "record_observations",
    "row_name",
    "said_text",
    "save_changes",
    "time_text",
]

LOCK_SECONDS: Final[float] = 5.0
"""How long to wait for another run of mesh; the command has something else to do."""

LABELS: Final[Mapping[str, str]] = {
    "firmware_version": "firmware",
    "build_env": "build",
    "bootloader_version": "bootloader",
    "hw_model": "hardware",
    "short_name": "short name",
    "long_name": "long name",
    "role": "role",
    "region": "region",
    "lora_ota": "LoRaOTA",
    "gps_lat": "latitude",
    "gps_lon": "longitude",
    "gps_alt": "altitude",
    KEY_COLUMN: "key",
}
"""What a line calls a column."""

_NUMBERS: Final[Mapping[str, Callable[[str], float]]] = {
    "gps_lat": float,
    "gps_lon": float,
    "gps_alt": int,
}
"""The columns whose value is a number in a row, as all are text in a :class:`Change`."""


@dataclass(frozen=True, slots=True)
class Recorded:
    """What was written of a reply.

    Attributes:
        facts: What the reply states, when the row has it now; else empty.
        changed: The columns that changed.
        discarded: What ``--discard-extra-content`` let go.
        skip: Why it was not written; ``None`` also for a reply that states no such facts.
        doubt: Why the image it calls installed may not run, also with recording turned off.
        would_change: With recording turned off, whether ``mesh dm record`` would write
            something; ``None`` when that is not known.
    """

    facts: Mapping[str, str] = field(default_factory=dict)
    changed: tuple[str, ...] = ()
    discarded: DiscardedContent | None = None
    skip: Skip | None = None
    doubt: Skip | None = None
    would_change: bool | None = None

    def to_json_dict(self) -> dict[str, object]:
        """Render it for ``--json``."""
        return {
            "recorded": dict(self.facts) or None,
            "changed": list(self.changed),
            "not_recorded": None if self.skip is None else self.skip.value,
            "discarded_extra_content": discarded_json(self.discarded),
        }


@dataclass(frozen=True, slots=True)
class Judged:
    """One node's observation, judged against its row.

    Attributes:
        row: The row.
        trust: How near to the node the source is.
        facts: What was observed, by column.
        changes: The cells to write; none when nothing is to be written.
        first_key: The node's own public key, to be filed as the database has none; its
            fact is that of :data:`~meshprovision.learn.decide.KEY_COLUMN`.
        is_read: Whether the node just said what it runs, so that ``last_updated_ts`` is
            set along with a change.
    """

    row: NodeRecord
    trust: Trust
    facts: Mapping[str, Fact]
    changes: tuple[Change, ...] = ()
    first_key: bytes = field(default=b"", repr=False)
    is_read: bool = False

    @property
    def is_news(self) -> bool:
        """Whether there is anything to write."""
        return bool(self.changes or self.first_key)

    @property
    def noted(self) -> tuple[Change, ...]:
        """What the journal is told: the changes, and a first key by its reference."""
        filed = Change(KEY_COLUMN, "", self.row.public_key_ref)
        return (*self.changes, *((filed,) if self.first_key else ()))


@dataclass(frozen=True, slots=True)
class Outcome:
    """What came of it.

    Attributes:
        written: The rows as they are now, each with what was judged before; only changed ones.
        discarded: What ``--discard-extra-content`` let go.
        skip: What kept everything from being written, ``None`` when nothing did.
        why: The error's message, when it was one.
    """

    written: tuple[tuple[Judged, NodeRecord], ...] = ()
    discarded: DiscardedContent | None = None
    skip: Skip | None = None
    why: str = ""


def has_database(ctx: CliContext) -> bool:
    """Whether the database file is there."""
    from meshprovision.db.ods import database_file_present

    return database_file_present(ctx.settings.db_path)


def record_observations(
    ctx: CliContext,
    cache_dir: Path,
    judge: Callable[[DbSession], Sequence[Judged]],
    *,
    first: Sequence[Judged] | None = None,
    discard_extra_content: bool = False,
    leave_if_open: bool = False,
) -> Outcome:
    """Write what may be written, in one save. An interrupt goes on to the caller.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        judge: Judges the observations against the rows of an open database. Called again
            under the lock.
        first: What it says of rows the command has read already; saves the first look.
        discard_extra_content: Whether to save over content mesh does not keep.
        leave_if_open: Whether to write nothing while LibreOffice has the file open, for
            what the next run learns again.

    Returns:
        What was written, or why nothing could be.

    Raises:
        KeyboardInterrupt: On Ctrl-C, or on a signal that counts as one.
    """
    try:
        if not has_database(ctx):
            return Outcome(skip=Skip.NO_DATABASE)
        if first is None:
            with ctx.open_database(refresh_copy=False, is_quiet=True) as db:
                first = judge(db)
        if not any(found.is_news for found in first):
            return Outcome()
        if leave_if_open and ctx.libreoffice_lock_marker(ctx.settings.db_path) is not None:
            return Outcome(skip=Skip.DATABASE_OPEN)
        with ctx.open_database(
            for_write=True,
            discard_extra_content=discard_extra_content,
            lock_timeout=LOCK_SECONDS,
        ) as db:
            written = save_changes(ctx, cache_dir, db, judge(db))
        return Outcome(written, db.discarded if written else None)
    except DatabaseLockedError:
        return Outcome(skip=Skip.DATABASE_BUSY)
    except (MeshprovisionError, OSError, ValueError) as exc:
        return Outcome(skip=Skip.DATABASE_ERROR, why=str(exc))


def save_changes(
    ctx: CliContext, cache_dir: Path, db: DbSession, found: Sequence[Judged]
) -> tuple[tuple[Judged, NodeRecord], ...]:
    """Write the changed cells and note them in the journal; the caller holds the lock.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        db: The database, open to write.
        found: What was judged against its rows.

    Returns:
        The changed rows as they are now, each with what was judged.
    """
    written = tuple(
        (
            judged,
            judged.row.with_updates(
                **{c.column: _NUMBERS.get(c.column, str)(c.after) for c in judged.changes}
            ),
        )
        for judged in found
        if judged.is_news
    )
    if not written:
        return ()
    now = datetime.now(tz=UTC)
    for judged, after in written:
        if judged.first_key:
            _file_key(db, judged, now)
        db.nodes.upsert(after, now=now, touch=judged.is_read)
    db.db.save()
    entries = [
        Entry(
            EntryKind.RECORDED,
            now,
            database_name(ctx.settings.db_path),
            judged.row.node_id,
            row_name(judged.row),
            change.column,
            change.before,
            change.after,
            judged.facts[change.column].source,
            judged.trust,
            judged.facts[change.column].at,
            proof=judged.facts[change.column].proof,
        )
        for judged, _ in written
        for change in judged.noted
    ]
    if not append_entries(cache_dir, entries):
        ctx.warn("the database was updated, but the journal of `mesh db learned` was not")
    return written


def _file_key(db: DbSession, judged: Judged, now: datetime) -> None:
    """File a node's own public key, as ``mesh adopt`` does; one on record stays."""
    from meshprovision.db.keys import KeyRecord

    record = KeyRecord.from_material(
        judged.row.node_id,
        KeyType.ADMIN_PUBLIC,
        judged.first_key,
        origin=KeyOrigin.CAPTURED,
        created_ts=now,
    )
    if db.keys.find(record.key_ref) is None:
        db.keys.upsert(record)


def row_name(row: NodeRecord) -> str:
    """Return what a line calls a node, on one line."""
    return terminal_safe(row.long_name or row.short_name or row.node.display)


def time_text(at: datetime, now: datetime) -> str:
    """Return a time in the local zone to the minute, without the date when it is today."""
    local = at.astimezone()
    is_today = local.date() == now.astimezone().date()
    return local.strftime("%H:%M" if is_today else "%Y-%m-%d %H:%M")


def exactness(column: str, value: str) -> str:
    """Return a value as a line shows it: a rounded coordinate with how far off it may be.

    Args:
        column: Its column.
        value: The value as the cell has it.
    """
    within = rounding_text(value) if column in ("gps_lat", "gps_lon") and value else ""
    return f"{terminal_safe(value)}, {within}" if within else terminal_safe(value)


def said_text(source: str, at: datetime, proof: str, now: datetime) -> str:
    """Say who stated a value, when, and for a probe what shows that it was the node.

    Args:
        source: The source.
        at: When it was so.
        proof: A key of :data:`~meshprovision.learn.decide.PROOFS`, or ``""``.
        now: The time.
    """
    proven = f", {PROOFS[proof].removesuffix(' (encrypted)')}" if proof else ""
    return f"{terminal_safe(source)} {time_text(at, now)}{proven}"


def print_changes(
    ctx: CliContext,
    verb: str,
    row: NodeRecord,
    after: NodeRecord,
    changes: Sequence[Change],
    *,
    facts: Mapping[str, Fact] | None = None,
) -> None:
    """Print one line for each cell that changes, the derived ``lora_ota`` included.

    Args:
        ctx: The shared CLI context.
        verb: What happened, such as ``recorded``.
        row: The row as it was.
        after: The row as it is, or would be.
        changes: The cells.
        facts: Who said so and when, by column; ``None`` to leave that out.
    """
    name = row_name(row)
    if row.management is ManagementMode.OBSERVED:
        name += " (only observed)"
    now = datetime.now(tz=UTC)
    for change in changes:
        fact = None if facts is None else facts[change.column]
        said = "" if fact is None else f" ({said_text(fact.source, fact.at, fact.proof, now)})"
        flag = " (older than before)" if change.is_older else ""
        ctx.info(
            f"{verb}: {name} {LABELS[change.column]} "
            f"{terminal_safe(change.before) or '(empty)'} -> "
            f"{exactness(change.column, change.after)}{said}{flag}"
        )
    if row.lora_ota is not after.lora_ota:
        ctx.info(
            f"{verb}: {name} LoRaOTA {row.lora_ota or '(empty)'} -> "
            f"{after.lora_ota or '(empty)'} (follows from the build)"
        )

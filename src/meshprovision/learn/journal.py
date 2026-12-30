"""The journal of what mesh wrote to the database by itself, and of what it left out.

``<cache dir>/learn/learned.jsonl`` holds one JSON object per line, the oldest first::

    {
        "v": 1,
        "kind": "recorded",
        "at": "2026-12-28T13:30:00+00:00",
        "db": "/home/me/nodes.ods",
        "node_id": "deadbe01",
        "name": "Hilltop",
        "column": "firmware_version",
        "before": "2.8.3",
        "after": "2.8.4",
        "source": "loranet",
        "trust": 1,
        "observed_at": "2026-12-28T13:28:00+00:00",
        "reason": "",
        "proof": "",
    }

``recorded`` is a cell that was written. ``differs`` is a difference that is only reported, and
``agrees`` ends one: a difference is noted again only when it changes. It is not the
airtime journal of ``mesh dm``, which is a budget and forgets after an hour.

It never holds a key: only the columns in :data:`COLUMNS` are written. At
:data:`MAX_BYTES` the file is renamed to ``learned.1.jsonl``, which replaces the one before, so
the two take at most twice that. A line that cannot be read is skipped. The database is written
first; a journal that cannot be written is no error of the command.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Final

from meshprovision.datasources.json_store import make_private_dirs
from meshprovision.db.locking import exclusive_lock
from meshprovision.errors import MeshprovisionError
from meshprovision.learn.decide import KEY_COLUMN, PROOFS, RECORDABLE, Known, Skip, Trust

__all__ = [
    "COLUMNS",
    "JOURNAL_FILENAME",
    "MAX_BYTES",
    "Entry",
    "EntryKind",
    "append_entries",
    "cell_date",
    "database_name",
    "known_by_column",
    "open_differences",
    "read_entries",
]

JOURNAL_FILENAME: Final[str] = "learn/learned.jsonl"
"""The journal, in the cache directory."""

OLDER_FILENAME: Final[str] = "learn/learned.1.jsonl"
"""What was the journal until it was full."""

MAX_BYTES: Final[int] = 256 * 1024
"""From this size on a new file is begun; a line takes about 300 bytes."""

COLUMNS: Final[frozenset[str]] = RECORDABLE | {
    "short_name",
    "long_name",
    "role",
    "region",
    "lora_ota",
    "gps_lat",
    "gps_lon",
    "gps_alt",
    KEY_COLUMN,
}
"""What a line may be about. Only ``mesh probe`` writes names, role, position and a first key,
whose line names its reference. ``region`` and ``lora_ota`` are only reported."""

_TRUST_CODES: Final[Mapping[Trust, int]] = {
    Trust.AGGREGATOR: 1,
    Trust.DIRECT: 2,
    Trust.HEARD: 3,
}
"""The numbers in a line. ``HEARD`` came last, and lines written before it must keep their sense."""

_TRUSTS: Final[Mapping[int, Trust]] = {code: trust for trust, code in _TRUST_CODES.items()}
_VERSION: Final[int] = 1
_TEXTS: Final[Mapping[str, str]] = {
    "database": "db",
    "node": "node_id",
    "name": "name",
    "column": "column",
    "before": "before",
    "after": "after",
    "source": "source",
}
"""The fields that are plain text, with their keys in a line."""
_LOCK_SECONDS: Final[float] = 2.0
_FILE_MODE: Final[int] = 0o600

_logger = logging.getLogger(__name__)


class EntryKind(StrEnum):
    """What a line says."""

    RECORDED = "recorded"
    DIFFERS = "differs"
    AGREES = "agrees"


@dataclass(frozen=True, slots=True)
class Entry:
    """One line.

    Attributes:
        kind: What it says.
        at: When it was written, in UTC.
        database: The database file it is about; a cache directory may serve several.
        node: The node's hex digits.
        name: What the node was called then.
        column: The column.
        before: What the row had.
        after: What the source said.
        source: The source, for example ``"loranet"``.
        trust: How near to the node the source is.
        observed_at: When it was so, by the source, in UTC.
        reason: For a difference in a column mesh does write, why it was left out.
        proof: For an answer to ``mesh probe``, a key of
            :data:`~meshprovision.learn.decide.PROOFS`; else ``""``.
    """

    kind: EntryKind
    at: datetime
    database: str
    node: str
    name: str
    column: str
    before: str
    after: str
    source: str
    trust: Trust
    observed_at: datetime
    reason: Skip | None = None
    proof: str = ""

    @property
    def topic(self) -> tuple[str, str]:
        """The node and column."""
        return self.node, self.column


def database_name(path: Path) -> str:
    """Return how the journal names a database file: its real path."""
    return os.path.realpath(path)


def append_entries(cache_dir: Path, entries: Sequence[Entry]) -> bool:
    """Add lines, and begin a new file first when this one is full. Never raises.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        entries: The lines; one about another column than :data:`COLUMNS` is left out.

    Returns:
        Whether they were written.
    """
    lines = [_to_line(entry) for entry in entries if entry.column in COLUMNS]
    if not lines:
        return True
    path = cache_dir / JOURNAL_FILENAME
    try:
        make_private_dirs(path.parent)
        with exclusive_lock(path, timeout=_LOCK_SECONDS):
            if path.exists() and path.stat().st_size >= MAX_BYTES:
                path.replace(cache_dir / OLDER_FILENAME)
            flags = os.O_RDWR | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
            with os.fdopen(os.open(path, flags, _FILE_MODE), "rb+") as handle:
                size = handle.seek(0, os.SEEK_END)
                # A write that was cut short must cost its own line only.
                handle.seek(max(0, size - 1))
                is_cut = size > 0 and handle.read(1) != b"\n"
                handle.write(("\n" if is_cut else "").encode() + "".join(lines).encode())
    except (OSError, MeshprovisionError) as exc:
        _logger.debug("could not write the journal %s: %s", path, exc)
        return False
    return True


def read_entries(cache_dir: Path, database: str) -> tuple[Entry, ...]:
    """Read the lines about one database, the oldest first. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        database: The database file, as :attr:`Entry.database` has it.
    """
    entries: list[Entry] = []
    for name in (OLDER_FILENAME, JOURNAL_FILENAME):
        try:
            with (cache_dir / name).open("rb") as handle:
                raw = handle.read(2 * MAX_BYTES)
        except FileNotFoundError:
            continue
        except OSError as exc:
            _logger.debug("could not read the journal %s: %s", name, exc)
            continue
        entries.extend(
            entry
            for line in raw.splitlines()
            if (entry := _from_line(line)) is not None and entry.database == database
        )
    return tuple(entries)


def known_by_column(entries: Iterable[Entry], node: str) -> dict[str, tuple[Known, ...]]:
    """Return what was recorded of a node's cells, by column.

    Args:
        entries: The lines of its database.
        node: Its hex digits.
    """
    known: dict[str, tuple[Known, ...]] = {}
    for entry in entries:
        if entry.kind is EntryKind.RECORDED and entry.node == node:
            before = known.get(entry.column, ())
            known[entry.column] = (*before, Known(entry.observed_at, entry.trust))
    return known


def cell_date(
    entries: Iterable[Entry], node: str, column: str, updated: datetime | None
) -> datetime | None:
    """Return from when a cell is: its row's date, or what was recorded in it since.

    Args:
        entries: The lines of its database.
        node: Its hex digits.
        column: The column.
        updated: The row's ``last_updated_ts``, which recording leaves alone.
    """
    known = known_by_column(entries, node).get(column, ())
    return max((*(k.at for k in known), *(() if updated is None else (updated,))), default=None)


def open_differences(entries: Iterable[Entry]) -> dict[tuple[str, str], Entry]:
    """Return the differences no later line ended, by node and column.

    Args:
        entries: The lines of one database, the oldest first.
    """
    found: dict[tuple[str, str], Entry] = {}
    for entry in entries:
        found.pop(entry.topic, None)
        if entry.kind is EntryKind.DIFFERS:
            found[entry.topic] = entry
    return found


def _to_line(entry: Entry) -> str:
    document: Mapping[str, object] = {
        "v": _VERSION,
        "kind": entry.kind.value,
        "at": entry.at.astimezone(UTC).isoformat(),
        "db": entry.database,
        "node_id": entry.node,
        "name": entry.name,
        "column": entry.column,
        "before": entry.before,
        "after": entry.after,
        "source": entry.source,
        "trust": _TRUST_CODES[entry.trust],
        "observed_at": entry.observed_at.astimezone(UTC).isoformat(),
        "reason": "" if entry.reason is None else entry.reason.value,
        "proof": entry.proof,
    }
    return json.dumps(document) + "\n"


def _from_line(line: bytes) -> Entry | None:
    """Read one line, ``None`` when it is damaged, foreign or of another version."""
    try:
        document = json.loads(line)
        if not isinstance(document, dict) or document.get("v") != _VERSION:
            return None
        texts = {name: document[key] for name, key in _TEXTS.items()}
        at, observed_at = (datetime.fromisoformat(document[key]) for key in ("at", "observed_at"))
        if not all(isinstance(text, str) for text in texts.values()):
            return None
        if at.tzinfo is None or observed_at.tzinfo is None or texts["column"] not in COLUMNS:
            return None
        return Entry(
            **texts,
            kind=EntryKind(document["kind"]),
            at=at,
            observed_at=observed_at,
            trust=_TRUSTS[document["trust"]],
            reason=Skip(document["reason"]) if document["reason"] else None,
            proof=proof if (proof := document.get("proof", "")) in PROOFS else "",
        )
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        return None

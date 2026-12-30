"""The value at which a website and a cell of the database last agreed.

``<cache dir>/learn/agreed.json`` has one value per database, node and column. When the cell
differs from it and the website still says the same, the cell was changed since, by a person or
by the node's own answer, and mesh leaves it alone (:mod:`meshprovision.learn.decide`). The row
itself cannot tell: a correction typed in LibreOffice has no date.

It is replaced as a whole, under a lock, and only when something in it changes. It never holds a
key: only the columns in :data:`meshprovision.learn.decide.RECORDABLE` are kept. A file that is
missing or damaged reads as empty.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from meshprovision.datasources.json_store import make_private_dirs, read_json, write_json
from meshprovision.db.locking import exclusive_lock
from meshprovision.errors import MeshprovisionError
from meshprovision.learn.decide import RECORDABLE

__all__ = ["AGREED_FILENAME", "MAX_CELLS", "Agreed", "read_agreed", "remember_agreed"]

AGREED_FILENAME: Final[str] = "learn/agreed.json"
"""The file, in the cache directory."""

MAX_CELLS: Final[int] = 5000
"""How many cells are kept; the ones that changed longest ago go first."""

_MAX_BYTES: Final[int] = 4 * 1024 * 1024
_VERSION: Final[int] = 1
_WHAT: Final[str] = "agreed website values"
_LOCK_SECONDS: Final[float] = 2.0

_logger = logging.getLogger(__name__)

_Cell = tuple[str, str, str]
"""The database, the node's hex digits and the column."""


@dataclass(frozen=True, slots=True)
class Agreed:
    """What a website said while the cell had it too.

    Attributes:
        value: The value.
        at: The newest time it is from, in UTC; ``None`` when the source did not date it.
    """

    value: str
    at: datetime | None = None


def read_agreed(cache_dir: Path, database: str) -> dict[tuple[str, str], Agreed]:
    """Read the values of one database, by node and column. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        database: The database file, by :func:`meshprovision.learn.journal.database_name`.
    """
    cells = _read(cache_dir)
    return {(node, column): cells[db, node, column] for db, node, column in cells if db == database}


def remember_agreed(
    cache_dir: Path, database: str, found: Mapping[tuple[str, str], Agreed]
) -> bool:
    """Keep where a website and the database agree now. Never raises.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        database: As for :func:`read_agreed`.
        found: The values, by node and column. An older one than what is kept is left out.

    Returns:
        Whether the file has them.
    """
    wanted = {(database, *cell): agreed for cell, agreed in found.items() if cell[1] in RECORDABLE}
    if not _newer(_read(cache_dir), wanted):
        return True
    path = cache_dir / AGREED_FILENAME
    try:
        make_private_dirs(path.parent)
        with exclusive_lock(path, timeout=_LOCK_SECONDS):
            cells = _read(cache_dir)
            news = _newer(cells, wanted)
            kept = {cell: agreed for cell, agreed in cells.items() if cell not in news}
            lines = [_to_line(cell, agreed) for cell, agreed in {**kept, **news}.items()]
            document = {"v": _VERSION, "cells": lines[-MAX_CELLS:]}
            return write_json(path, document, what=_WHAT)
    except (OSError, MeshprovisionError) as exc:
        _logger.debug("could not write the %s: %s", _WHAT, exc)
        return False


def _newer(cells: Mapping[_Cell, Agreed], wanted: Mapping[_Cell, Agreed]) -> dict[_Cell, Agreed]:
    """Return what of ``wanted`` says something that ``cells`` does not have yet."""
    return {
        cell: agreed
        for cell, agreed in wanted.items()
        if (known := cells.get(cell)) is None or _is_news(known, agreed)
    }


def _is_news(known: Agreed, agreed: Agreed) -> bool:
    if known.at is not None and agreed.at is not None:
        return agreed.at > known.at
    return agreed.value != known.value or (known.at is None and agreed.at is not None)


def _to_line(cell: _Cell, agreed: Agreed) -> list[str]:
    at = "" if agreed.at is None else agreed.at.astimezone(UTC).isoformat()
    return [*cell, agreed.value, at]


def _read(cache_dir: Path) -> dict[_Cell, Agreed]:
    document = read_json(cache_dir / AGREED_FILENAME, max_bytes=_MAX_BYTES, what=_WHAT)
    if not isinstance(document, dict) or document.get("v") != _VERSION:
        return {}
    lines = document.get("cells")
    found = map(_from_line, lines if isinstance(lines, list) else [])
    return dict(cell for cell in found if cell is not None)


def _from_line(line: object) -> tuple[_Cell, Agreed] | None:
    if not isinstance(line, list) or not all(isinstance(text, str) for text in line):
        return None
    try:
        database, node, column, value, stamp = line
        at = datetime.fromisoformat(stamp) if stamp else None
        if column not in RECORDABLE or (at is not None and at.tzinfo is None):
            return None
        at = at and at.astimezone(UTC)  # some dates of year 1 and 9999 have none in UTC
    except (ValueError, OverflowError):
        return None
    return (database, node, column), Agreed(value, at)

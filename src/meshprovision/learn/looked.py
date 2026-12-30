"""When mesh last compared a database with what a website or a device says of its nodes.

``<cache dir>/learn/looked.json`` holds one time per database. The journal
(:mod:`meshprovision.learn.journal`) has a line only where something differed, so it cannot tell
"nothing was new" from "nobody looked"; ``mesh next`` needs to.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from meshprovision.datasources.json_store import make_private_dirs, read_json, write_json
from meshprovision.db.locking import exclusive_lock
from meshprovision.errors import MeshprovisionError

if TYPE_CHECKING:
    from pathlib import Path

__all__ = ["LOOKED_FILENAME", "last_look", "note_look"]

LOOKED_FILENAME: Final[str] = "learn/looked.json"
"""The file, in the cache directory."""

_EVERY: Final[timedelta] = timedelta(hours=1)
"""How exact the time has to be: ``--watch`` looks every minute or so."""

_MAX_DATABASES: Final[int] = 100
_MAX_BYTES: Final[int] = 1024 * 1024
_VERSION: Final[int] = 1
_WHAT: Final[str] = "time of the last comparison"
_LOCK_SECONDS: Final[float] = 2.0

_logger = logging.getLogger(__name__)


def last_look(cache_dir: Path, database: str) -> datetime | None:
    """Return when a database was last compared, ``None`` if never. Creates nothing.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        database: The database file, by :func:`meshprovision.learn.journal.database_name`.
    """
    return _read(cache_dir).get(database)


def note_look(cache_dir: Path, database: str, now: datetime) -> bool:
    """Keep that a database was compared now. Never raises.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        database: As for :func:`last_look`.
        now: The time, in UTC.

    Returns:
        Whether the file has it, or a time less than an hour before it.
    """
    last = last_look(cache_dir, database)
    if last is not None and timedelta() <= now - last < _EVERY:
        return True
    path = cache_dir / LOOKED_FILENAME
    try:
        make_private_dirs(path.parent)
        with exclusive_lock(path, timeout=_LOCK_SECONDS):
            others = {name: at for name, at in _read(cache_dir).items() if name != database}
            kept = [*others.items(), (database, now)][-_MAX_DATABASES:]
            times = {name: at.astimezone(UTC).isoformat() for name, at in kept}
            return write_json(path, {"v": _VERSION, "databases": times}, what=_WHAT)
    except (OSError, MeshprovisionError) as exc:
        _logger.debug("could not write the %s: %s", _WHAT, exc)
        return False


def _read(cache_dir: Path) -> dict[str, datetime]:
    document = read_json(cache_dir / LOOKED_FILENAME, max_bytes=_MAX_BYTES, what=_WHAT)
    if not isinstance(document, dict) or document.get("v") != _VERSION:
        return {}
    times = document.get("databases")
    found: dict[str, datetime] = {}
    for name, text in times.items() if isinstance(times, dict) else ():
        try:
            at = datetime.fromisoformat(text)
            if at.tzinfo is not None:
                found[name] = at.astimezone(UTC)  # some dates of year 1 and 9999 have none in UTC
        except (TypeError, ValueError, OverflowError):
            continue
    return found

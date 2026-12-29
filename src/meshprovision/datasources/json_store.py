"""Small JSON files kept next to the HTTP cache: read tolerantly, replaced atomically.

The lorastats region memo and the cached lorastats region list are hints
that can always be rebuilt, so neither may ever stop a run: a file that is
missing, unreadable, oversized or not JSON reads as ``None``, and a failed
write is skipped (:func:`write_json` returns ``False``). Both are logged at
DEBUG, never raised. A write goes to a
temp file created owner-only (the cache directory holds node data) and
replaces the target in one ``os.replace``, so a reader never sees half a
file. A run killed between the two leaves the temp file behind: a store's
sweep removes those over :data:`TEMP_MAX_AGE_SECONDS` old
(:func:`sweep_temps`).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import uuid
from typing import TYPE_CHECKING, Any, Final

from meshprovision.db import fs_primitives

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "TEMP_MAX_AGE_SECONDS",
    "create_json",
    "make_private_dirs",
    "read_json",
    "sweep_temps",
    "write_json",
]

_logger = logging.getLogger(__name__)

_FILE_MODE: Final[int] = 0o600
_DIR_MODE: Final[int] = 0o700

TEMP_MAX_AGE_SECONDS: Final[float] = 3600.0
"""How old a left-behind temp file must be before a sweep removes it.

A write takes well under a second; a younger temp may be another
process's write in progress."""

_TEMP_RE: Final[re.Pattern[str]] = re.compile(r"\.json\.tmp-[0-9]+-[0-9a-f]{32}\Z")
"""The name :func:`write_json` and :func:`create_json` give a temp file."""


def make_private_dirs(directory: Path) -> None:
    """Create ``directory`` and every missing parent, each owner-only.

    ``Path.mkdir(mode=..., parents=True)`` gives the mode to the last
    directory only: with a umask of 0 the ones between would be writable by
    everyone. A directory that exists is left as it is. A root that is not
    there (a Windows drive that is gone) is its own parent: its ``mkdir``
    fails, as any other's.

    Args:
        directory: The directory.

    Raises:
        OSError: If one cannot be created, or something else is in its place.
    """
    if directory.parent != directory and not directory.parent.is_dir():
        make_private_dirs(directory.parent)
    directory.mkdir(mode=_DIR_MODE, exist_ok=True)


def read_json(path: Path, *, max_bytes: int, what: str) -> Any:
    """Read and decode one JSON file, or ``None`` when that is not possible.

    Args:
        path: The file.
        max_bytes: The largest file read; a larger one is ignored.
        what: What the file is, for the DEBUG log.

    Returns:
        The decoded value, or ``None`` when the file is missing (silently),
        cannot be read, is larger than ``max_bytes``, or is not JSON.
    """
    try:
        with path.open("rb") as handle:
            raw = handle.read(max_bytes + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        _logger.debug("could not read the %s %s: %s", what, path, exc)
        return None
    if len(raw) > max_bytes:
        _logger.debug("ignoring the %s %s: too large", what, path)
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError) as exc:
        _logger.debug("ignoring the %s %s: %s", what, path, exc)
        return None


def write_json(path: Path, document: object, *, what: str, durable: bool = False) -> bool:
    """Replace ``path`` with ``document`` as JSON, atomically; never raises.

    Missing parent directories are created owner-only
    (:func:`make_private_dirs`), the file owner-only.

    Args:
        path: The file.
        document: A JSON-serializable value.
        what: What the file is, for the DEBUG log.
        durable: Also flush the file and its directory to the disk, for a file
            that cannot be rebuilt. A file that cannot be flushed is not
            written; flushing the directory is best effort, as it comes after
            the replacement.

    Returns:
        Whether the file was written. A failure (an unwritable directory,
        a full disk) is logged at DEBUG only; a caller that depends on the
        file says so itself.
    """
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        make_private_dirs(path.parent)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(json.dumps(document).encode("utf-8"))
            if durable:
                handle.flush()
                fs_primitives.fsync_fd(handle.fileno())
        tmp.replace(path)
        if durable:
            fs_primitives.fsync_dir(path.parent)
    except OSError as exc:
        _logger.debug("could not write the %s %s: %s", what, path, exc)
        return False
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
    return True


def create_json(path: Path, document: object, *, what: str) -> bool | None:
    """Write ``document`` as JSON to ``path`` only if nothing is there; never raises.

    Like :func:`write_json`, but a file (or link) already at ``path`` is
    never replaced, also one another process creates at the same moment:
    the temp file is hard-linked into place, which fails when ``path``
    exists. Where hard links are not supported, ``path`` is created
    exclusively and written in place.

    Args:
        path: The file.
        document: A JSON-serializable value.
        what: What the file is, for the DEBUG log.

    Returns:
        ``True`` when written, ``None`` when ``path`` already exists,
        ``False`` when the write failed (logged at DEBUG).
    """
    raw = json.dumps(document).encode("utf-8")
    tmp = path.with_name(f"{path.name}.tmp-{os.getpid()}-{uuid.uuid4().hex}")
    try:
        make_private_dirs(path.parent)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
        try:
            os.link(tmp, path)
        except FileExistsError:
            return None
        except OSError as exc:
            _logger.debug("no hard link for the %s %s (%s); writing it in place", what, path, exc)
            return _create_in_place(path, raw)
    except OSError as exc:
        _logger.debug("could not write the %s %s: %s", what, path, exc)
        return False
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
    return True


def _create_in_place(path: Path, raw: bytes) -> bool | None:
    """Create ``path`` exclusively and write ``raw`` to it (see :func:`create_json`).

    Raises:
        OSError: If it cannot be created (other than existing) or written;
            a half-written file is removed.
    """
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _FILE_MODE)
    except FileExistsError:
        return None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(raw)
    except OSError:
        with contextlib.suppress(OSError):
            path.unlink()
        raise
    return True


def sweep_temps(directory: Path, *, now: float) -> None:
    """Remove the temp files killed writes left in ``directory``; never raises.

    Only names :func:`write_json` and :func:`create_json` give their temp
    files (``<name>.json.tmp-<pid>-<uuid>``), last modified at least
    :data:`TEMP_MAX_AGE_SECONDS` before ``now``; a link is removed, never
    followed. A failure is logged at DEBUG.

    Args:
        directory: The store's directory.
        now: The current time, epoch seconds.
    """
    try:
        entries = [entry for entry in directory.iterdir() if _TEMP_RE.search(entry.name)]
    except OSError as exc:
        _logger.debug("could not list %s for left-behind temp files: %s", directory, exc)
        return
    for entry in entries:
        try:
            if entry.lstat().st_mtime > now - TEMP_MAX_AGE_SECONDS:
                continue
            entry.unlink()
        except OSError as exc:
            _logger.debug("could not remove the left-behind temp file %s: %s", entry, exc)

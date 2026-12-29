"""Cross-process advisory write locking for a single target file.

Format-agnostic, like :mod:`meshprovision.db.atomic_writer`: this module
locks a *sidecar* file next to the target and never touches the target
itself. The sidecar is deliberate -- ``flock`` locks an inode, and
:func:`~meshprovision.db.atomic_writer.atomic_write` installs a brand-new
inode at the target path on every write, so a lock taken on the target
itself would be silently dropped by the very operation it is meant to
guard.

Only writers take this lock, and today they all arrive by one path:
:meth:`~meshprovision.cli.common.CliContext.open_database` with
``for_write=True``, or that may create the file (``must_exist=False``).
That is not an assumption this module makes -- a
command that operates on raw files may call :func:`exclusive_lock`
directly when it needs to, and ``mesh db restore`` is designed to do
exactly that when it lands. What it must not be read to include is
``mesh db backup``, which copies the raw file and deliberately takes no
lock of any kind (see
:func:`~meshprovision.cli.db_cmd.db_backup`). Readers and raw-file
copiers do not need one: every write to the target installs a new inode
with a single ``os.replace()``, so an ``open()`` that already resolved
the path keeps reading the version it opened, through to completion.
A raw copy (``cp``, ``shutil.copy2``) therefore always yields one complete, self-consistent
version of the target -- the pre-write one or the post-write one, never
a mixture -- with no lock involved.

Advisory only, and POSIX only: on a platform without ``fcntl`` the lock
degrades to a documented no-op, logged once at WARNING rather than
raised, so an un-guarded write is never silently mistaken for a guarded
one by an operator who saw no message at all.

The default timeout can be overridden two ways -- an explicit ``timeout``
argument, and the ``MESHPROVISION_LOCK_TIMEOUT`` environment variable
(read at call time, so a test's ``monkeypatch.setenv`` always takes
effect). Neither alone suffices for every caller: the environment
variable is the only lever a CLI invocation (which threads no timeout
parameter through ``open_database``) can pull, and the explicit argument
is what a direct unit test wants without depending on ambient state.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import math
import os
import stat
import time
from types import ModuleType
from typing import TYPE_CHECKING, Final

from meshprovision.db import fs_primitives
from meshprovision.errors import AtomicWriteError, DatabaseLockedError, SettingsError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

fcntl: ModuleType | None
try:
    import fcntl
except ImportError:  # pragma: no cover - exercised via a monkeypatched sentinel
    fcntl = None

__all__ = [
    "DEFAULT_LOCK_TIMEOUT",
    "LOCK_SUFFIX",
    "LOCK_TIMEOUT_ENV",
    "exclusive_lock",
    "is_lock_available",
    "lock_path_for",
    "try_lock",
]

_logger = logging.getLogger(__name__)

LOCK_SUFFIX: Final[str] = ".lock"
"""Suffix appended to a target path to derive its sidecar lock file path."""

DEFAULT_LOCK_TIMEOUT: Final[float] = 60.0
"""Default number of seconds :func:`exclusive_lock` polls before giving up.

Sized for the transaction the write lock actually guards -- the whole
device provisioning conversation, not just the database save. A single
reboot-triggering section write already costs
:data:`~meshprovision.provisioning.apply.DEFAULT_SETTLE_SECONDS` (5s)
plus, on a lost connection, up to
:data:`~meshprovision.provisioning.apply.DEFAULT_RECONNECT_ATTEMPTS`
backoff-spaced reconnect attempts; a multi-section plan easily runs well
past a minute. A short default here doesn't fail safer -- it just makes
two callers provisioning two *unrelated* devices concurrently (this
project's own normal fleet workflow) spuriously collide on
:class:`~meshprovision.errors.DatabaseLockedError` on almost every run.
"""

LOCK_TIMEOUT_ENV: Final[str] = "MESHPROVISION_LOCK_TIMEOUT"
"""Environment variable overriding the lock-acquisition timeout."""

_POLL_INTERVAL: Final[float] = 0.1
_LOCK_FILE_MODE: Final[int] = 0o600

_CONTENTION_ERRNOS: Final[frozenset[int]] = frozenset({errno.EAGAIN, errno.EWOULDBLOCK})
"""Errnos a non-blocking ``flock`` uses to mean "another holder has it".

Anything else -- ``ENOLCK`` from a filesystem out of lock records, ``EIO``,
``EBADF`` -- is a real failure that polling cannot resolve, so it is raised
immediately instead of waited out. ``EAGAIN`` and ``EWOULDBLOCK`` are the
same value on Linux; both are named because POSIX does not require that.
"""

_warned_no_fcntl = False


def lock_path_for(target: Path) -> Path:
    """Derive a target file's sidecar lock path.

    Args:
        target: The file being protected.

    Returns:
        ``target``, resolved (non-strict) and with :data:`LOCK_SUFFIX`
        appended to its name, for example ``data/nodes_db.ods.lock`` for
        ``data/nodes_db.ods``. Resolving means a symlinked database's
        lock sits beside the real file rather than the symlink, so two
        workspaces addressing the same real file through different paths
        contend for the same lock -- consistent with
        :func:`~meshprovision.db.atomic_writer.atomic_write`, which
        resolves for the same reason.

    Raises:
        AtomicWriteError: If ``target`` cannot be resolved (for example a
            symlink loop, see
            :func:`~meshprovision.db.fs_primitives.resolve_path`).
    """
    resolved = fs_primitives.resolve_path(target)
    return resolved.with_name(resolved.name + LOCK_SUFFIX)


def _resolve_timeout(timeout: float | None) -> float:
    """Resolve the effective timeout: explicit argument, then env var, then default.

    Args:
        timeout: An explicit timeout, or ``None`` to fall back to the
            environment variable / default.

    Returns:
        The timeout, in seconds. An unset or empty
        :data:`LOCK_TIMEOUT_ENV` resolves to
        :data:`DEFAULT_LOCK_TIMEOUT`.

    Raises:
        SettingsError: If :data:`LOCK_TIMEOUT_ENV` is set to anything
            other than a finite, non-negative number of seconds. This
            matches how :class:`~meshprovision.config.settings.Settings`
            rejects a malformed ``MESHPROVISION_CACHE_TTL``: a malformed value
            is an operator typo, and substituting a default for it
            produces symptoms harder to diagnose than one loud refusal.
    """
    if timeout is not None:
        return timeout
    raw = os.environ.get(LOCK_TIMEOUT_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_LOCK_TIMEOUT
    try:
        value = float(raw)
    except ValueError as exc:
        raise SettingsError(f"{LOCK_TIMEOUT_ENV} must be a number of seconds, got {raw!r}") from exc
    if not math.isfinite(value):
        raise SettingsError(f"{LOCK_TIMEOUT_ENV} must be a finite number of seconds, got {raw!r}")
    if value < 0:
        raise SettingsError(f"{LOCK_TIMEOUT_ENV} must not be negative, got {raw!r}")
    return value


def is_lock_available() -> bool:
    """Tell whether :func:`exclusive_lock` really locks on this platform.

    Returns:
        ``False`` without ``fcntl``, where it only warns.
    """
    return fcntl is not None


def _warn_no_fcntl_once() -> None:
    """Log the non-POSIX degradation warning at most once per process."""
    global _warned_no_fcntl
    if _warned_no_fcntl:
        return
    _warned_no_fcntl = True
    _logger.warning(
        "database write locking is unavailable on this platform; concurrent "
        "`mesh` runs are not protected"
    )


_MAX_PID: Final[int] = 2**31 - 1
"""The largest pid any platform hands out (a signed 32-bit ``pid_t``)."""


def _read_holder_pid(fd: int) -> int | None:
    """Best-effort read of the pid recorded in an already-open lock file.

    Args:
        fd: The lock file's open file descriptor.

    Returns:
        The recorded pid, or ``None`` if the file is empty, unreadable,
        or does not hold a plain integer in a pid's range (1 to
        :data:`_MAX_PID`) -- a holder killed between acquiring the lock
        and recording its pid leaves this ``None``, and that is treated
        as an ordinary, expected case, not an error.
    """
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        raw = os.read(fd, 32)
    except OSError:
        return None
    try:
        pid = int(raw.decode("ascii").strip())
    except (UnicodeDecodeError, ValueError):
        return None
    return pid if 0 < pid <= _MAX_PID else None


def _record_holder_pid(fd: int) -> None:
    """Best-effort write of the current process's pid into an acquired lock file.

    Args:
        fd: The lock file's open file descriptor, already ``flock``-ed.
    """
    with contextlib.suppress(OSError):
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, str(os.getpid()).encode("ascii"))


@contextlib.contextmanager
def exclusive_lock(target: Path, *, timeout: float | None = None) -> Iterator[None]:
    """Hold an exclusive cross-process write lock on ``target``'s sidecar file.

    Acquires a ``flock`` on ``<target>.lock`` (creating it at mode
    ``0o600`` if needed -- never ``target`` itself, see the module
    docstring for why) and releases it on any exit from the ``with``
    block, including an exception. The sidecar is never unlinked: doing
    so would let a third process create a fresh file at the same path
    and lock a different inode while an earlier holder still believes it
    owns the original one. The holder's pid is written into the sidecar
    (best effort, for :class:`DatabaseLockedError`'s hint) unless the
    sidecar has more than one hard link, in which case a WARNING is logged
    and the lock is still taken.

    On a platform without ``fcntl`` this is a no-op that logs a WARNING
    once per process and otherwise proceeds as if the lock were held.

    Args:
        target: The database file to protect. The lock itself is taken
            on ``target``'s sidecar, derived via :func:`lock_path_for`.
        timeout: Seconds to poll before giving up. ``None`` (the
            default) resolves :data:`LOCK_TIMEOUT_ENV`, falling back to
            :data:`DEFAULT_LOCK_TIMEOUT` when it is unset or empty.

    Yields:
        Nothing.

    Raises:
        AtomicWriteError: If the sidecar lock file cannot be created or
            opened (a read-only filesystem, a missing parent directory,
            a permissions error, a symbolic link planted at its path) or
            is not a regular file, or if ``flock`` fails for any reason
            other than contention (``ENOLCK`` on a filesystem out of
            lock records, for example) -- a filesystem failure unrelated
            to contention, which polling cannot resolve.
        DatabaseLockedError: If another process holds the lock and does
            not release it within the resolved timeout.
        SettingsError: If :data:`LOCK_TIMEOUT_ENV` is set to a malformed
            value. Raised before the sidecar lock file is created, so a
            misconfigured environment leaves nothing behind. Not raised
            on a platform without ``fcntl``, where the lock is a no-op
            and the timeout governs nothing.
    """
    if fcntl is None:
        _warn_no_fcntl_once()
        yield
        return

    lock_path = lock_path_for(target)
    resolved_timeout = _resolve_timeout(timeout)
    try:
        # O_NOFOLLOW: the pid is written into this file, so a lock path
        # planted as a symlink must not redirect that write elsewhere.
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, _LOCK_FILE_MODE)
    except OSError as exc:
        raise AtomicWriteError(
            f"Failed to create the database lock file {lock_path}: {exc}",
            path=str(target),
            hint=(
                f"{lock_path} must be a regular file; delete it and mesh recreates it."
                if exc.errno == errno.ELOOP
                else None
            ),
        ) from exc

    try:
        lock_stat = os.fstat(fd)
        if not stat.S_ISREG(lock_stat.st_mode):
            raise AtomicWriteError(
                f"The database lock file {lock_path} is not a regular file.",
                path=str(target),
                hint=f"Delete {lock_path}; mesh recreates it.",
            )
        deadline = time.monotonic() + resolved_timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in _CONTENTION_ERRNOS:
                    raise AtomicWriteError(
                        f"Failed to acquire the database lock file {lock_path}: {exc}",
                        path=str(target),
                    ) from exc
                if time.monotonic() >= deadline:
                    holder_pid = _read_holder_pid(fd)
                    raise DatabaseLockedError(
                        f"Another mesh command is using the node database: {target}",
                        path=str(target),
                        holder_pid=holder_pid,
                        hint=(
                            "Another mesh write command"
                            f"{f' (pid {holder_pid})' if holder_pid else ''} holds "
                            "the write lock (provision, adopt, admin bootstrap or "
                            "import, db forget, renumber or restore, fleet add or set, "
                            "init); it may be waiting at a confirmation prompt, or simply still "
                            "talking to a device. Wait for it to finish, or check for a stale "
                            "process. If this happens routinely with normal "
                            "concurrent fleet use, raise MESHPROVISION_LOCK_TIMEOUT "
                            f"(currently resolves to {resolved_timeout}s). Read-only "
                            "commands (`mesh status`, `mesh db verify`, `mesh db "
                            "backup`) are never blocked."
                        ),
                    ) from None
                time.sleep(_POLL_INTERVAL)
        # O_NOFOLLOW does not stop a hard link: one planted at the lock path
        # is another file, which the pid must not overwrite. The lock itself
        # still works (and backup tools hard-link files legitimately).
        if lock_stat.st_nlink == 1:
            _record_holder_pid(fd)
        else:
            _logger.warning(
                "%s has %d hard links; not writing the holder pid into it",
                lock_path,
                lock_stat.st_nlink,
            )
        yield
    finally:
        os.close(fd)


_TRY_LOCK_ATTEMPTS: Final[int] = 3
"""How often :func:`try_lock` opens its lock file again after it was replaced."""


@contextlib.contextmanager
def try_lock(lock_path: Path) -> Iterator[bool]:
    """Try, without waiting, to hold an exclusive ``flock`` on ``lock_path``.

    For a job that another process doing the same job right now makes
    unnecessary: the caller skips it when the lock is busy, and otherwise
    does it as it would without any lock. Never waits and never raises:
    when locking is unavailable (no ``fcntl``, a lock file that cannot be
    created or opened or is not a regular file, a ``flock`` failing for a
    reason other than contention) the job is done unguarded, as it would
    be without this lock. The lock file (created at mode ``0o600``, never
    through a symbolic link) is not unlinked afterwards, for the reason
    :func:`exclusive_lock` gives; nothing is written into it. A lock taken
    on a file that was unlinked or replaced meanwhile (a holder removing
    it, see :meth:`~meshprovision.network.store.RegionStore`'s sweep) is
    no lock: the path is opened again, a few times, then the job is
    skipped as busy.

    Args:
        lock_path: The lock file itself (not a target to derive one from).

    Yields:
        ``True`` when another process holds the lock (the caller skips its
        job), else ``False`` (held, or unavailable); the lock, when taken,
        is released on any exit from the ``with`` block.
    """
    if fcntl is None:
        yield False
        return
    fd: int | None = None
    busy = True
    try:
        for _ in range(_TRY_LOCK_ATTEMPTS):
            fd, busy = _try_lock_once(lock_path)
            if fd is None or busy or _still_at(fd, lock_path):
                break
            os.close(fd)
            fd, busy = None, True
        yield busy
    finally:
        if fd is not None:
            os.close(fd)


def _try_lock_once(lock_path: Path) -> tuple[int | None, bool]:
    """Open ``lock_path`` and try once to ``flock`` it.

    Returns:
        ``(fd, busy)``: the open descriptor (``None`` when locking is
        unavailable, see :func:`try_lock`) and whether another process
        holds the lock.
    """
    assert fcntl is not None  # noqa: S101 -- checked by the caller
    try:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, _LOCK_FILE_MODE)
    except OSError as exc:
        _logger.debug("lock %s unavailable: %s", lock_path, exc)
        return None, False
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            _logger.debug("lock %s unavailable: not a regular file", lock_path)
            os.close(fd)
            return None, False
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        busy = exc.errno in _CONTENTION_ERRNOS
        if not busy:
            _logger.debug("lock %s unavailable: %s", lock_path, exc)
        return fd, busy
    return fd, False


def _still_at(fd: int, path: Path) -> bool:
    """Tell whether the open file ``fd`` is still the one at ``path``."""
    try:
        here, there = os.fstat(fd), path.lstat()
    except OSError:
        return False
    return (here.st_dev, here.st_ino) == (there.st_dev, there.st_ino)

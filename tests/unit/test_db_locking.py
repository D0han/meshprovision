"""Tests for meshprovision.db.locking."""

from __future__ import annotations

import errno
import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from meshprovision.db import locking
from meshprovision.errors import AtomicWriteError, DatabaseLockedError, SettingsError

try:
    import fcntl
except ImportError:  # pragma: no cover - exercised only on non-POSIX platforms
    fcntl = None  # type: ignore[assignment]

pytestmark = pytest.mark.unit

_POSIX_ONLY = pytest.mark.skipif(os.name != "posix", reason="flock is POSIX-only")


@_POSIX_ONLY
def test_second_exclusive_lock_in_the_same_process_is_refused(tmp_path: Path) -> None:
    # Proves flock (not fcntl.lockf) was used: lockf is per-process and would
    # let two handles in one process acquire the "same" lock without
    # conflict, passing this test for the wrong reason.
    target = tmp_path / "nodes_db.ods"
    with (
        locking.exclusive_lock(target, timeout=1.0),
        pytest.raises(DatabaseLockedError),
        locking.exclusive_lock(target, timeout=0.1),
    ):
        pass


@_POSIX_ONLY
def test_lock_is_released_on_exit_and_reacquirable(tmp_path: Path) -> None:
    target = tmp_path / "nodes_db.ods"
    with locking.exclusive_lock(target, timeout=1.0):
        pass
    with locking.exclusive_lock(target, timeout=0.1):
        pass  # would raise DatabaseLockedError if the first lock had leaked


@_POSIX_ONLY
def test_lock_is_released_when_the_block_raises(tmp_path: Path) -> None:
    target = tmp_path / "nodes_db.ods"
    with pytest.raises(RuntimeError, match="boom"), locking.exclusive_lock(target, timeout=1.0):
        raise RuntimeError("boom")
    with locking.exclusive_lock(target, timeout=0.1):
        pass  # would raise DatabaseLockedError if the first lock had leaked


@_POSIX_ONLY
def test_lock_file_is_not_removed_on_release(tmp_path: Path) -> None:
    target = tmp_path / "nodes_db.ods"
    with locking.exclusive_lock(target, timeout=1.0):
        pass
    assert locking.lock_path_for(target).is_file()


@_POSIX_ONLY
def test_lock_file_records_the_holder_pid(tmp_path: Path) -> None:
    target = tmp_path / "nodes_db.ods"
    with locking.exclusive_lock(target, timeout=1.0):
        content = locking.lock_path_for(target).read_text(encoding="ascii")
    assert content.strip() == str(os.getpid())


@_POSIX_ONLY
def test_lock_file_holds_only_the_new_holder_pid_after_a_longer_stale_one(
    tmp_path: Path,
) -> None:
    """A shorter pid written over a longer one must not keep the old one's tail ("12399")."""
    target = tmp_path / "nodes_db.ods"
    lock_path = locking.lock_path_for(target)
    stale_pid = "9" * (len(str(os.getpid())) + 3)
    lock_path.write_text(stale_pid, encoding="ascii")
    lock_path.chmod(0o600)

    with locking.exclusive_lock(target, timeout=1.0):
        content = lock_path.read_text(encoding="ascii")

    assert content == str(os.getpid())


@_POSIX_ONLY
def test_locked_error_hint_mentions_the_timeout_env_var(tmp_path: Path) -> None:
    """The hint must proactively surface the tuning knob, not just say "wait"."""
    target = tmp_path / "nodes_db.ods"
    with (
        locking.exclusive_lock(target, timeout=1.0),
        pytest.raises(DatabaseLockedError) as excinfo,
        locking.exclusive_lock(target, timeout=0.1),
    ):
        pass
    assert "MESHPROVISION_LOCK_TIMEOUT" in (excinfo.value.hint or "")
    assert "0.1" in (excinfo.value.hint or "")


@_POSIX_ONLY
def test_locked_error_names_the_holder_pid(tmp_path: Path) -> None:
    target = tmp_path / "nodes_db.ods"
    with (
        locking.exclusive_lock(target, timeout=1.0),
        pytest.raises(DatabaseLockedError) as excinfo,
        locking.exclusive_lock(target, timeout=0.1),
    ):
        pass
    assert excinfo.value.holder_pid == os.getpid()


@_POSIX_ONLY
def test_locked_error_reports_no_pid_when_the_holder_never_recorded_one(
    tmp_path: Path,
) -> None:
    # A holder killed between acquiring flock and writing its pid must
    # degrade gracefully -- holder_pid is None, not a raised exception.
    assert fcntl is not None
    target = tmp_path / "nodes_db.ods"
    lock_path = locking.lock_path_for(target)
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with (
            pytest.raises(DatabaseLockedError) as excinfo,
            locking.exclusive_lock(target, timeout=0.1),
        ):
            pass
        assert excinfo.value.holder_pid is None
    finally:
        os.close(fd)


@_POSIX_ONLY
def test_lock_file_is_owner_only(tmp_path: Path) -> None:
    target = tmp_path / "nodes_db.ods"
    with locking.exclusive_lock(target, timeout=1.0):
        pass
    mode = locking.lock_path_for(target).stat().st_mode & 0o777
    assert mode == 0o600


@_POSIX_ONLY
def test_lock_file_creation_failure_raises_atomic_write_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "nodes_db.ods"
    lock_path = locking.lock_path_for(target)
    real_open = os.open

    def _fail_open(path: object, *args: object, **kwargs: object) -> int:
        if path == lock_path:
            raise OSError("Read-only file system")
        return real_open(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(locking.os, "open", _fail_open)
    with (
        pytest.raises(AtomicWriteError) as excinfo,
        locking.exclusive_lock(target, timeout=0.1),
    ):
        pass
    assert excinfo.value.path == str(target)


@_POSIX_ONLY
def test_flock_failure_unrelated_to_contention_raises_atomic_write_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = tmp_path / "nodes_db.ods"
    attempts = 0

    def _fail_flock(fd: int, operation: int) -> None:
        nonlocal attempts
        attempts += 1
        raise OSError(errno.ENOLCK, "No locks available")

    def _never_sleep(seconds: float) -> None:
        raise AssertionError(
            f"exclusive_lock polled after a non-contention flock failure "
            f"({seconds}s); ENOLCK must fail immediately, not wait out the timeout"
        )

    monkeypatch.setattr(locking.fcntl, "flock", _fail_flock)
    monkeypatch.setattr(locking.time, "sleep", _never_sleep)

    # A deliberately long timeout: if the errno check regresses, the sleep
    # tripwire fires on the first poll instead of the suite stalling for 30s.
    with (
        pytest.raises(AtomicWriteError) as excinfo,
        locking.exclusive_lock(target, timeout=30.0),
    ):
        pass

    assert excinfo.value.path == str(target)
    assert attempts == 1
    assert "No locks available" in str(excinfo.value)


@_POSIX_ONLY
def test_contended_lock_polls_until_the_holder_releases_within_the_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Contention inside the timeout is waited out, not refused on the first EWOULDBLOCK."""
    target = tmp_path / "nodes_db.ods"
    real_flock = locking.fcntl.flock
    attempts = 0

    def _busy_twice(fd: int, operation: int) -> None:
        nonlocal attempts
        attempts += 1
        if attempts <= 2:
            raise OSError(errno.EWOULDBLOCK, "Resource temporarily unavailable")
        real_flock(fd, operation)

    sleeps: list[float] = []
    monkeypatch.setattr(locking.fcntl, "flock", _busy_twice)
    monkeypatch.setattr(locking.time, "sleep", sleeps.append)

    with locking.exclusive_lock(target, timeout=30.0):
        pass

    assert attempts == 3
    assert sleeps == [locking._POLL_INTERVAL, locking._POLL_INTERVAL]


@_POSIX_ONLY
def test_a_lock_held_for_good_is_given_up_at_the_deadline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A fake clock that only waiting moves: a deadline never reached fails, not hangs."""
    now = [1000.0]
    sleeps: list[float] = []

    def _wait(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds
        assert len(sleeps) <= 100, "still waiting long after the deadline"

    def _busy(_fd: int, _operation: int) -> None:
        raise OSError(errno.EWOULDBLOCK, "Resource temporarily unavailable")

    monkeypatch.setattr(locking.fcntl, "flock", _busy)
    monkeypatch.setattr(locking, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=_wait))
    monkeypatch.setattr(locking, "_POLL_INTERVAL", 0.25)

    with (
        pytest.raises(DatabaseLockedError),
        locking.exclusive_lock(tmp_path / "nodes_db.ods", timeout=1.0),
    ):
        pass

    assert sleeps == [0.25] * 4


def test_lock_is_a_noop_without_fcntl(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(locking, "fcntl", None)
    monkeypatch.setattr(locking, "_warned_no_fcntl", False)
    target = tmp_path / "nodes_db.ods"
    with locking.exclusive_lock(target):
        pass
    assert not locking.lock_path_for(target).exists()


def test_no_fcntl_warning_is_emitted_once_not_per_acquisition(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(locking, "fcntl", None)
    monkeypatch.setattr(locking, "_warned_no_fcntl", False)
    target = tmp_path / "nodes_db.ods"
    with caplog.at_level(logging.WARNING, logger="meshprovision.db.locking"):
        with locking.exclusive_lock(target):
            pass
        with locking.exclusive_lock(target):
            pass
    matches = [r for r in caplog.records if "unavailable on this platform" in r.message]
    assert len(matches) == 1


def test_resolve_timeout_prefers_explicit_argument_then_env_then_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(locking.LOCK_TIMEOUT_ENV, raising=False)
    assert locking._resolve_timeout(None) == locking.DEFAULT_LOCK_TIMEOUT
    assert locking._resolve_timeout(2.5) == 2.5

    monkeypatch.setenv(locking.LOCK_TIMEOUT_ENV, "1.5")
    assert locking._resolve_timeout(None) == 1.5
    assert locking._resolve_timeout(3.0) == 3.0


@pytest.mark.parametrize(
    "raw", ["not-a-number", "inf", "-inf", "Infinity", "nan", "NaN", "-5", "-1", "-0.5", "10s"]
)
def test_resolve_timeout_rejects_a_malformed_env_value(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv(locking.LOCK_TIMEOUT_ENV, raw)
    with pytest.raises(SettingsError) as excinfo:
        locking._resolve_timeout(None)
    assert locking.LOCK_TIMEOUT_ENV in str(excinfo.value)


@pytest.mark.parametrize("raw", ["", "   "])
def test_resolve_timeout_treats_an_empty_env_value_as_unset(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv(locking.LOCK_TIMEOUT_ENV, raw)
    assert locking._resolve_timeout(None) == locking.DEFAULT_LOCK_TIMEOUT


@_POSIX_ONLY
def test_exclusive_lock_refuses_a_malformed_env_timeout_without_creating_the_lock_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(locking.LOCK_TIMEOUT_ENV, "inf")
    target = tmp_path / "nodes_db.ods"

    with pytest.raises(SettingsError), locking.exclusive_lock(target):
        pass

    assert not locking.lock_path_for(target).exists()


@_POSIX_ONLY
def test_read_holder_pid_returns_none_when_the_lock_file_cannot_be_read(
    tmp_path: Path,
) -> None:
    # A closed descriptor makes the lseek/read raise EBADF for real, with
    # no monkeypatching -- the same degrade-to-None contract as an empty
    # or garbage pid file, on the OS-failure path instead.
    fd = os.open(tmp_path / "nodes_db.ods.lock", os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    assert locking._read_holder_pid(fd) is None


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"4242\n", 4242),
        (b"0", None),
        (b"-17", None),
        (b"2147483647", 2147483647),
        (b"2147483648", None),
        (b"99999999999", None),
        (b"x", None),
    ],
)
def test_read_holder_pid_keeps_only_a_pid_in_range(
    tmp_path: Path, content: bytes, expected: int | None
) -> None:
    path = tmp_path / "nodes_db.ods.lock"
    path.write_bytes(content)
    fd = os.open(path, os.O_RDONLY)
    try:
        assert locking._read_holder_pid(fd) == expected
    finally:
        os.close(fd)


# --- lock_path_for resolves a symlinked target (B3) -----------------------------


def test_lock_path_for_resolves_a_symlinked_target(tmp_path: Path) -> None:
    real_dir = tmp_path / "shared"
    real_dir.mkdir()
    real_target = real_dir / "nodes_db.ods"
    real_target.write_bytes(b"x")
    link_dir = tmp_path / "ws1" / "data"
    link_dir.mkdir(parents=True)
    link = link_dir / "nodes_db.ods"
    link.symlink_to(real_target)

    assert locking.lock_path_for(link) == locking.lock_path_for(real_target)
    assert locking.lock_path_for(link) == real_target.with_name(
        real_target.name + locking.LOCK_SUFFIX
    )


@_POSIX_ONLY
def test_exclusive_lock_contends_across_a_symlink_and_the_real_path(tmp_path: Path) -> None:
    real_dir = tmp_path / "shared"
    real_dir.mkdir()
    real_target = real_dir / "nodes_db.ods"
    real_target.write_bytes(b"x")
    link_dir = tmp_path / "ws1" / "data"
    link_dir.mkdir(parents=True)
    link = link_dir / "nodes_db.ods"
    link.symlink_to(real_target)

    with (
        locking.exclusive_lock(real_target, timeout=1.0),
        pytest.raises(DatabaseLockedError),
        locking.exclusive_lock(link, timeout=0.1),
    ):
        pass
    assert not (link_dir / "nodes_db.ods.lock").exists()


@_POSIX_ONLY
def test_a_lock_path_planted_as_a_symlink_is_never_followed(tmp_path: Path) -> None:
    target = tmp_path / "nodes_db.ods"
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me", encoding="utf-8")
    locking.lock_path_for(target).symlink_to(victim)

    with (
        pytest.raises(AtomicWriteError, match="Failed to create the database lock file") as excinfo,
        locking.exclusive_lock(target, timeout=0),
    ):
        pass

    assert victim.read_text(encoding="utf-8") == "keep me"
    assert excinfo.value.hint is not None
    assert "must be a regular file" in excinfo.value.hint


@_POSIX_ONLY
def test_a_lock_path_that_is_not_a_regular_file_is_refused(tmp_path: Path) -> None:
    target = tmp_path / "nodes_db.ods"
    os.mkfifo(locking.lock_path_for(target))

    with (
        pytest.raises(AtomicWriteError, match="is not a regular file") as excinfo,
        locking.exclusive_lock(target, timeout=0),
    ):
        pass

    assert excinfo.value.hint == f"Delete {locking.lock_path_for(target)}; mesh recreates it."


@_POSIX_ONLY
def test_a_lock_path_hard_linked_to_another_file_is_locked_without_writing_into_it(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """O_NOFOLLOW does not stop a hard link: the pid overwrote the linked file."""
    target = tmp_path / "nodes_db.ods"
    victim = tmp_path / "victim.txt"
    victim.write_text("precious contents", encoding="utf-8")
    os.link(victim, locking.lock_path_for(target))

    with (
        caplog.at_level(logging.WARNING, logger="meshprovision.db.locking"),
        locking.exclusive_lock(target, timeout=0),
        pytest.raises(DatabaseLockedError) as excinfo,
        locking.exclusive_lock(target, timeout=0),
    ):
        pass

    assert victim.read_text(encoding="utf-8") == "precious contents"
    assert excinfo.value.holder_pid is None
    assert [record.getMessage() for record in caplog.records] == [
        f"{locking.lock_path_for(target)} has 2 hard links; not writing the holder pid into it"
    ]


@_POSIX_ONLY
def test_locked_error_hint_blames_any_mesh_write_command_not_only_provision(
    tmp_path: Path,
) -> None:
    # adopt, db forget/renumber/restore and init take the same lock, and
    # adopt can hold it at its confirmation prompt.
    target = tmp_path / "nodes_db.ods"
    with (
        locking.exclusive_lock(target, timeout=1.0),
        pytest.raises(DatabaseLockedError) as excinfo,
        locking.exclusive_lock(target, timeout=0.1),
    ):
        pass
    hint = excinfo.value.hint or ""
    assert f"Another mesh write command (pid {os.getpid()}) holds the write lock" in hint
    for holder in (
        "provision",
        "adopt",
        "admin bootstrap",
        "db forget",
        "renumber",
        "restore",
        "fleet add or set",
    ):
        assert holder in hint


# ---------------------------------------------------------------------------
# try_lock: one non-blocking attempt, never raising.
# ---------------------------------------------------------------------------


def test_try_lock_is_held_then_busy_for_a_second_holder_then_released(tmp_path: Path) -> None:
    lock_path = tmp_path / "fetch.lock"

    with locking.try_lock(lock_path) as busy:
        assert busy is False
        with locking.try_lock(lock_path) as second:
            assert second is True
    with locking.try_lock(lock_path) as again:
        assert again is False
    assert lock_path.is_file()
    assert lock_path.read_bytes() == b""
    assert lock_path.stat().st_mode & 0o777 == 0o600


def test_try_lock_is_released_when_the_block_raises(tmp_path: Path) -> None:
    lock_path = tmp_path / "fetch.lock"

    with pytest.raises(RuntimeError), locking.try_lock(lock_path):
        raise RuntimeError

    with locking.try_lock(lock_path) as busy:
        assert busy is False


def test_try_lock_goes_ahead_when_the_lock_file_cannot_be_opened(tmp_path: Path) -> None:
    lock_path = tmp_path / "fetch.lock"
    lock_path.mkdir()

    with locking.try_lock(lock_path) as busy:
        assert busy is False


def test_try_lock_never_follows_a_symlink(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    lock_path = tmp_path / "fetch.lock"
    lock_path.symlink_to(target)

    with locking.try_lock(lock_path) as busy:
        assert busy is False
    assert not target.exists()


def test_try_lock_goes_ahead_when_flock_fails_for_another_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert locking.fcntl is not None

    def _no_locks(_fd: int, _op: int) -> None:
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(locking.fcntl, "flock", _no_locks)

    with locking.try_lock(tmp_path / "fetch.lock") as busy:
        assert busy is False


def test_try_lock_goes_ahead_without_fcntl(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(locking, "fcntl", None)

    with locking.try_lock(tmp_path / "fetch.lock") as busy:
        assert busy is False
    assert not (tmp_path / "fetch.lock").exists()


def test_try_lock_ignores_a_lock_path_that_is_not_a_regular_file(tmp_path: Path) -> None:
    """A FIFO planted at the path, locked by someone, must not make every run skip its job."""
    assert fcntl is not None
    lock_path = tmp_path / "fetch.lock"
    os.mkfifo(lock_path)
    fd = os.open(lock_path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with locking.try_lock(lock_path) as busy:
            assert busy is False
    finally:
        os.close(fd)


def test_try_lock_takes_the_lock_on_the_file_now_at_the_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The file was unlinked between open and flock: a lock on it would guard nothing."""
    assert locking.fcntl is not None
    lock_path = tmp_path / "fetch.lock"
    real_flock = locking.fcntl.flock
    calls: list[int] = []

    def _unlinked_first(fd: int, op: int) -> None:
        if not calls:
            lock_path.unlink()
        calls.append(fd)
        real_flock(fd, op)

    monkeypatch.setattr(locking.fcntl, "flock", _unlinked_first)

    with locking.try_lock(lock_path) as busy:
        assert busy is False
        monkeypatch.setattr(locking.fcntl, "flock", real_flock)
        with locking.try_lock(lock_path) as other:
            assert other is True
    assert len(calls) == 2


def test_try_lock_is_not_held_on_a_file_another_one_took_the_place_of(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The path exists, but as a new file: whoever locks that one would not see this lock."""
    assert locking.fcntl is not None
    lock_path = tmp_path / "fetch.lock"
    real_flock = locking.fcntl.flock
    attempts: list[int] = []

    def _always_replaced(fd: int, op: int) -> None:
        attempts.append(fd)
        lock_path.unlink()
        lock_path.touch()
        real_flock(fd, op)

    monkeypatch.setattr(locking.fcntl, "flock", _always_replaced)

    with locking.try_lock(lock_path) as busy:
        assert busy is True
    assert len(attempts) == 3


def test_try_lock_skips_as_busy_when_the_file_keeps_being_replaced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert locking.fcntl is not None
    lock_path = tmp_path / "fetch.lock"
    real_flock = locking.fcntl.flock

    def _always_unlinked(fd: int, op: int) -> None:
        lock_path.unlink()
        real_flock(fd, op)

    monkeypatch.setattr(locking.fcntl, "flock", _always_unlinked)

    with locking.try_lock(lock_path) as busy:
        assert busy is True


_FD_DIR = Path("/proc/self/fd")


def _open_fds() -> int:
    return sum(1 for _ in _FD_DIR.iterdir())


@pytest.mark.skipif(not _FD_DIR.is_dir(), reason="needs /proc/self/fd")
def test_try_lock_closes_every_file_it_reopens_and_tries_a_bounded_number_of_times(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """r79 tests: each replaced file's descriptor is closed before the next attempt."""
    assert locking.fcntl is not None
    lock_path = tmp_path / "fetch.lock"
    real_flock = locking.fcntl.flock
    attempts: list[int] = []

    def _always_unlinked(fd: int, op: int) -> None:
        attempts.append(fd)
        lock_path.unlink()
        real_flock(fd, op)

    monkeypatch.setattr(locking.fcntl, "flock", _always_unlinked)
    before = _open_fds()

    with locking.try_lock(lock_path) as busy:
        assert busy is True
        assert _open_fds() == before

    assert len(attempts) == 3  # a few, not one and not unbounded
    assert _open_fds() == before


@pytest.mark.skipif(not _FD_DIR.is_dir(), reason="needs /proc/self/fd")
def test_try_lock_closes_a_lock_path_that_is_not_a_regular_file(tmp_path: Path) -> None:
    lock_path = tmp_path / "fetch.lock"
    os.mkfifo(lock_path)
    keep_open = os.open(lock_path, os.O_RDWR)  # so opening the FIFO never blocks
    try:
        before = _open_fds()
        with locking.try_lock(lock_path) as busy:
            assert busy is False
            assert _open_fds() == before
    finally:
        os.close(keep_open)

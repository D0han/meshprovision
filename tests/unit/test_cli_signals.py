"""SIGTERM and SIGHUP inside :func:`terminate_as_interrupt` act like Ctrl-C.

Every signal here goes to a child process this test started, never to the
test runner itself.
"""

from __future__ import annotations

import os
import pty
import select
import shlex
import shutil
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

import meshprovision
from meshprovision.cli import signals
from meshprovision.cli.signals import (
    HANGUP_REPEAT_WINDOW,
    TerminationSignal,
    terminate_as_interrupt,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

pytestmark = pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="POSIX signals")

_TIMEOUT: Final[float] = 20.0

_CHILD: Final[str] = textwrap.dedent(
    """
    import sys, time
    from meshprovision.cli.signals import TerminationSignal, terminate_as_interrupt

    hang_in_cleanup = sys.argv[1] == "hang"
    try:
        with terminate_as_interrupt():
            try:
                print("ready", flush=True)
                time.sleep(30)
            finally:
                if hang_in_cleanup:
                    # Still inside the block: a hung disconnect.
                    print("cleaning up", flush=True)
                    time.sleep(30)
        print("not interrupted", flush=True)
    except TerminationSignal as exc:
        print(f"interrupted {exc.signal_name}", flush=True)
        print(f"is KeyboardInterrupt {isinstance(exc, KeyboardInterrupt)}", flush=True)
    sys.exit(130)
    """
)


def _child_env() -> dict[str, str]:
    src = str(Path(meshprovision.__file__).parent.parent)
    return {**os.environ, "PYTHONPATH": os.pathsep.join([src, os.environ.get("PYTHONPATH", "")])}


def _default_dispositions() -> None:
    """Undo an inherited ignore (``nohup``, a daemonized CI runner) in a child.

    Every test then starts from the same dispositions, whatever ran pytest.
    """
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, signal.SIG_DFL)


@pytest.fixture
def default_dispositions() -> Iterator[None]:
    """The same, around an in-process test, restoring what was there."""
    saved = {signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGHUP)}
    _default_dispositions()
    yield
    for signum, handler in saved.items():
        signal.signal(signum, handler)


def _spawn(
    mode: str = "plain", preexec_fn: Callable[[], object] = _default_dispositions
) -> subprocess.Popen[str]:
    proc = subprocess.Popen(
        [sys.executable, "-c", _CHILD, mode],
        stdout=subprocess.PIPE,
        text=True,
        env=_child_env(),
        preexec_fn=preexec_fn,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline() == "ready\n"
    return proc


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_a_termination_signal_raises_a_keyboard_interrupt(signum: int) -> None:
    proc = _spawn()
    proc.send_signal(signum)
    out, _ = proc.communicate(timeout=_TIMEOUT)

    name = signal.Signals(signum).name
    assert out == f"interrupted {name}\nis KeyboardInterrupt True\n"
    assert proc.returncode == 130


def test_a_second_signal_still_kills_a_process_that_hangs_while_cleaning_up() -> None:
    proc = _spawn("hang")
    assert proc.stdout is not None
    proc.send_signal(signal.SIGTERM)
    assert proc.stdout.readline() == "cleaning up\n"
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=_TIMEOUT)

    assert out == ""

    assert proc.returncode == -signal.SIGTERM


def _ignore_sighup() -> None:
    _default_dispositions()
    signal.signal(signal.SIGHUP, signal.SIG_IGN)


def test_an_inherited_ignored_sighup_stays_ignored() -> None:
    """``nohup mesh provision ...`` must survive the terminal going away."""
    proc = _spawn(preexec_fn=_ignore_sighup)
    proc.send_signal(signal.SIGHUP)
    # Still running: SIGTERM is the one that ends it.
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=_TIMEOUT)

    assert out == "interrupted SIGTERM\nis KeyboardInterrupt True\n"


@pytest.mark.usefixtures("default_dispositions")
def test_the_previous_handlers_come_back_after_the_block() -> None:
    before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)}
    with terminate_as_interrupt():
        assert signal.getsignal(signal.SIGTERM) != before[signal.SIGTERM]
        assert signal.getsignal(signal.SIGHUP) != before[signal.SIGHUP]
    assert {s: signal.getsignal(s) for s in before} == before


def test_a_handler_set_outside_python_is_left_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    """``getsignal`` gives None for it: it could not be put back, so none is installed."""
    installed: list[tuple[int, object]] = []
    monkeypatch.setattr(signal, "getsignal", lambda _signum: None)
    monkeypatch.setattr(
        signal, "signal", lambda signum, handler: installed.append((signum, handler))
    )

    with terminate_as_interrupt():
        pass

    assert installed == []


def test_nothing_is_installed_off_the_main_thread() -> None:
    before = signal.getsignal(signal.SIGTERM)
    seen: list[object] = []

    def _worker() -> None:
        with terminate_as_interrupt():
            seen.append(signal.getsignal(signal.SIGTERM))

    thread = threading.Thread(target=_worker)
    thread.start()
    thread.join(_TIMEOUT)

    assert seen == [before]


def test_the_signal_name_is_reported() -> None:
    assert TerminationSignal(signal.SIGHUP).signal_name == "SIGHUP"


_HANGUP_CHILD: Final[str] = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from meshprovision.cli.common import handle_cli_errors
    from meshprovision.cli.signals import terminate_as_interrupt
    from meshprovision.cli.streams import OperatorConsole, print_operator_line

    marker = Path(sys.argv[1])

    @handle_cli_errors
    def run():
        with terminate_as_interrupt():
            print("ready", flush=True)
            try:
                time.sleep(30)
            finally:
                for _ in range(3):
                    print_operator_line(OperatorConsole(stderr=True), "Disconnecting...")
                marker.write_text("cleanup ran")

    run()
    """
)


def test_a_hangup_with_a_dead_terminal_still_cleans_up_and_exits_interrupted(
    tmp_path: Path,
) -> None:
    """The terminal is gone after SIGHUP: writing to it fails (EIO), harmlessly."""
    marker = tmp_path / "marker"
    pid, master = pty.fork()
    if pid == 0:  # pragma: no cover -- replaced by the child interpreter
        _default_dispositions()
        argv = [sys.executable, "-c", _HANGUP_CHILD, str(marker)]
        os.execve(sys.executable, argv, _child_env())  # noqa: S606 -- a fixed interpreter, no shell
    try:
        seen = b""
        while b"ready" not in seen:
            readable, _, _ = select.select([master], [], [], _TIMEOUT)
            assert readable, "the child never started"
            seen += os.read(master, 1024)
    finally:
        # Hangs up the child's terminal: the kernel sends it SIGHUP.
        os.close(master)
    _, status = os.waitpid(pid, 0)

    assert os.waitstatus_to_exitcode(status) == 130
    assert marker.read_text() == "cleanup ran"


_SLOW_CLEANUP_CHILD: Final[str] = textwrap.dedent(
    """
    import sys, time
    from pathlib import Path
    from meshprovision.cli.signals import terminate_as_interrupt

    marker = Path(sys.argv[1])
    with terminate_as_interrupt():
        marker.with_suffix(".ready").touch()
        try:
            time.sleep(30)
        finally:
            # Stands in for committing the settings transaction over serial.
            time.sleep(0.5)
            marker.write_text("cleanup ran")
    """
)


def _pause(seconds: float) -> None:
    """Really wait: the root conftest stubs ``time.sleep``."""
    threading.Event().wait(seconds)


def _wait_for(path: Path) -> bool:
    deadline = time.monotonic() + _TIMEOUT
    while not path.exists():
        if time.monotonic() > deadline:
            return False
        _pause(0.05)
    return True


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_dropped_ssh_session_still_finishes_the_cleanup(tmp_path: Path) -> None:
    """An interactive shell's hangup delivers SIGHUP twice, about 0.1 ms apart.

    bash passes its own SIGHUP on to its jobs, then the kernel sends the
    foreground process group another: the second must not end the cleanup
    the first one started.
    """
    marker = tmp_path / "marker"
    script = tmp_path / "child.py"
    script.write_text(_SLOW_CLEANUP_CHILD, encoding="utf-8")
    bash = shutil.which("bash")
    assert bash is not None
    pid, master = pty.fork()
    if pid == 0:  # pragma: no cover -- replaced by the shell
        _default_dispositions()
        os.execve(bash, [bash, "--norc", "--noprofile", "-i"], _child_env())  # noqa: S606
    try:
        command = shlex.join([sys.executable, str(script), str(marker)])
        os.write(master, f"{command}\n".encode())
        assert _wait_for(marker.with_suffix(".ready")), "the child never started"
        # Let the shell settle with the job in the foreground.
        _pause(0.3)
    finally:
        # The SSH connection drops: the terminal hangs up.
        os.close(master)
    os.waitpid(pid, 0)

    assert _wait_for(marker), "the second SIGHUP ended the cleanup"
    assert marker.read_text() == "cleanup ran"


def test_a_repeated_sighup_during_cleanup_is_ignored_but_sigterm_still_kills() -> None:
    proc = _spawn("hang")
    assert proc.stdout is not None
    proc.send_signal(signal.SIGHUP)
    assert proc.stdout.readline() == "cleaning up\n"
    proc.send_signal(signal.SIGHUP)
    _pause(0.3)
    assert proc.poll() is None
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=_TIMEOUT)

    assert out == ""
    assert proc.returncode == -signal.SIGTERM


def test_a_sighup_after_the_repeat_window_still_kills_a_hung_process() -> None:
    proc = _spawn("hang")
    assert proc.stdout is not None
    proc.send_signal(signal.SIGTERM)
    assert proc.stdout.readline() == "cleaning up\n"
    _pause(HANGUP_REPEAT_WINDOW + 0.2)
    proc.send_signal(signal.SIGHUP)
    out, _ = proc.communicate(timeout=_TIMEOUT)

    assert out == ""
    assert proc.returncode == -signal.SIGHUP


class _Recorder:
    """A previous handler that only records, so no test signal kills anything."""

    def __init__(self) -> None:
        self.seen: list[int] = []

    def __call__(self, signum: int, _frame: object) -> None:
        self.seen.append(signum)


@pytest.fixture
def recorder() -> Iterator[_Recorder]:
    saved = {signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGHUP)}
    rec = _Recorder()
    for signum in saved:
        signal.signal(signum, rec)
    yield rec
    for signum, handler in saved.items():
        signal.signal(signum, handler)


def _deliver(signum: int) -> None:
    """Run the installed handler the way a signal would, without sending one."""
    handler = signal.getsignal(signum)
    assert callable(handler)
    handler(signum, None)


@pytest.mark.parametrize("first", [signal.SIGTERM, signal.SIGHUP])
def test_the_repeat_rule(recorder: _Recorder, monkeypatch: pytest.MonkeyPatch, first: int) -> None:
    now = [100.0]
    monkeypatch.setattr(signals, "_clock", lambda: now[0])
    with terminate_as_interrupt():
        with pytest.raises(TerminationSignal):
            _deliver(first)
        # SIGTERM is back to what it was at once.
        assert signal.getsignal(signal.SIGTERM) is recorder
        now[0] += HANGUP_REPEAT_WINDOW - 0.01
        _deliver(signal.SIGHUP)
        assert recorder.seen == []
        now[0] += 0.02
        _deliver(signal.SIGHUP)
        assert recorder.seen == [signal.SIGHUP]
        assert signal.getsignal(signal.SIGHUP) is recorder
    assert signal.getsignal(signal.SIGTERM) is recorder
    assert signal.getsignal(signal.SIGHUP) is recorder


def test_no_repeat_handler_is_left_after_the_block(recorder: _Recorder) -> None:
    with terminate_as_interrupt():
        with pytest.raises(TerminationSignal):
            _deliver(signal.SIGHUP)
        assert signal.getsignal(signal.SIGHUP) is not recorder
    assert signal.getsignal(signal.SIGHUP) is recorder
    assert signal.getsignal(signal.SIGTERM) is recorder

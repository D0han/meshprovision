"""SIGTERM and SIGHUP inside :func:`terminate_as_interrupt` act like Ctrl-C.

Every signal here goes to a child process this test started, never to the
test runner itself.
"""

from __future__ import annotations

import os
import pty
import select
import signal
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

import meshprovision
from meshprovision.cli.signals import TerminationSignal, terminate_as_interrupt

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

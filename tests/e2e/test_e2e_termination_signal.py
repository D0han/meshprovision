"""SIGTERM and SIGHUP in the middle of a device write behave like Ctrl-C.

``mesh provision`` runs in a forked child (the test runner itself is never
signalled); a section write blocks until the parent sends the signal.
"""

from __future__ import annotations

import json
import os
import select
import signal
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.db import ods, pending_keys
from meshprovision.errors import ExitCode
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")

_TIMEOUT: Final[float] = 30.0


def _run_child(runner: CliRunner, env: dict[str, str], dev: FakeMeshInterface, ready: int) -> bytes:
    def _block(_section: str) -> BaseException:
        os.write(ready, b"x")
        # Not time.sleep: tests/conftest.py stubs it, so the write would not block.
        select.select([], [], [], _TIMEOUT)
        return RuntimeError("the parent never sent the signal")

    dev.fail_sections = frozenset({"lora"})
    dev.fail_exc = _block
    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)
    report = {
        "exit_code": result.exit_code,
        "stderr": result.stderr,
        "calls": list(dev.localNode.transaction_calls),
    }
    return json.dumps(report).encode()


def _read_all(fd: int) -> bytes:
    chunks: list[bytes] = []
    deadline = time.monotonic() + _TIMEOUT
    while True:
        ready, _, _ = select.select([fd], [], [], max(0.0, deadline - time.monotonic()))
        if not ready:
            raise AssertionError("the child did not finish")
        chunk = os.read(fd, 65536)
        if not chunk:
            return b"".join(chunks)
        chunks.append(chunk)


def _provision_and_signal(
    runner: CliRunner, env: dict[str, str], dev: FakeMeshInterface, signum: int
) -> dict[str, object]:
    ready_r, ready_w = os.pipe()
    out_r, out_w = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover -- the child reports through the pipe
        status = 1
        try:
            # Independent of an inherited ignore (nohup, a daemonized runner).
            for default in (signal.SIGTERM, signal.SIGHUP):
                signal.signal(default, signal.SIG_DFL)
            os.close(ready_r)
            os.close(out_r)
            os.write(out_w, _run_child(runner, env, dev, ready_w))
            status = 0
        finally:
            os._exit(status)
    os.close(ready_w)
    os.close(out_w)
    try:
        readable, _, _ = select.select([ready_r], [], [], _TIMEOUT)
        assert readable, "the child never reached the device write"
        assert os.read(ready_r, 1) == b"x"
        os.kill(pid, signum)
        out = _read_all(out_r)
    except BaseException:
        os.kill(pid, signal.SIGKILL)
        raise
    finally:
        _, status = os.waitpid(pid, 0)
        os.close(ready_r)
        os.close(out_r)
    assert os.waitstatus_to_exitcode(status) == 0
    report: dict[str, object] = json.loads(out)
    return report


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_a_termination_signal_mid_write_commits_and_keeps_the_pending_keypair(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, signum: int
) -> None:
    dev = bus.use(FakeMeshInterface("deadbe01"))
    db_path = Path(env["MESHPROVISION_DB_PATH"])

    report = _provision_and_signal(runner, env, dev, signum)

    assert report["exit_code"] == int(ExitCode.INTERRUPTED)
    stderr = str(report["stderr"])
    assert f"Interrupted by {signal.Signals(signum).name}." in stderr
    # The open settings transaction was still committed.
    calls = report["calls"]
    assert isinstance(calls, list)
    assert calls[-1] == "<commit>"
    assert "<begin>" in calls
    assert "Disconnecting..." in stderr
    pending_path = pending_keys.pending_key_path(db_path, dev.nid)
    assert str(pending_path) in stderr
    assert "the next `mesh provision` of this node recovers it." in stderr
    assert pending_path.is_file()
    assert ods.load_database(db_path).nodes == ()

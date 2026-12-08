"""A dead STDERR never decides what the device or the database gets.

``mesh provision --yes 2>&1 | head`` closes the pipe while the device is half
written. Operator lines are dropped from then on (``cli/streams.py``); a
``--json`` document or report that cannot be written still fails the
command, and a dead STDOUT before any write still stops it before the device
is touched.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.db import ods
from meshprovision.db.nodes import NodeRecord
from meshprovision.provisioning import apply as apply_mod
from meshprovision.provisioning import plan as plan_mod
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_SRC = Path(__file__).resolve().parents[2] / "src"


class _DeadPipe(io.StringIO):
    """A stream whose reader went away: every write is a broken pipe."""

    def write(self, _s: str) -> int:
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        """Nothing is buffered here; CliRunner flushes on its way out."""


def _rows(env: dict[str, str]) -> list[NodeRecord]:
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    return [NodeRecord.from_row(row) for row in loaded.nodes]


def _assert_fully_provisioned(iface: FakeMeshInterface, env: dict[str, str]) -> None:
    assert iface.localNode.written_sections[-1] == "security"
    assert len(bytes(iface.localNode.localConfig.security.public_key)) == 32
    rows = _rows(env)
    assert [row.node_id for row in rows] == ["deadbe01"]
    assert rows[0].ble_pin is not None


def test_stderr_dying_at_the_mid_plan_reboot_line_still_finishes_the_plan_and_the_row(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    iface = bus.use(FakeMeshInterface("deadbe01"))
    real_apply = apply_mod.apply_plan

    def apply_with_stderr_gone(*args: Any, **kwargs: Any) -> apply_mod.ApplyOutcome:
        # Not monkeypatch: CliRunner restores its own sys.stderr on exit.
        sys.stderr = _DeadPipe()
        return real_apply(*args, **kwargs)

    monkeypatch.setattr(apply_mod, "apply_plan", apply_with_stderr_gone)

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0
    # The reboot line ("Waiting for the device to reboot ...") was the first
    # one lost; nothing after it reached the operator.
    assert "do not unplug" not in result.stderr
    assert "Database updated" not in result.stderr
    _assert_fully_provisioned(iface, env)


def test_stderr_dying_after_the_verified_write_still_saves_the_row(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    iface = bus.use(FakeMeshInterface("deadbe01"))
    real_apply = apply_mod.apply_plan

    def apply_then_stderr_gone(*args: Any, **kwargs: Any) -> apply_mod.ApplyOutcome:
        outcome = real_apply(*args, **kwargs)
        sys.stderr = _DeadPipe()
        return outcome

    monkeypatch.setattr(apply_mod, "apply_plan", apply_then_stderr_gone)

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0
    assert "do not unplug" in result.stderr
    assert "Device public key" not in result.stderr
    _assert_fully_provisioned(iface, env)


@pytest.mark.parametrize("json_output", [False, True], ids=["text", "json"])
def test_a_dead_stdout_before_any_write_still_stops_the_run(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    monkeypatch: pytest.MonkeyPatch,
    json_output: bool,
) -> None:
    iface = bus.use(FakeMeshInterface("deadbe01"))
    real_build = plan_mod.build_plan

    def build_then_stdout_gone(*args: Any, **kwargs: Any) -> plan_mod.ChangePlan:
        change_plan = real_build(*args, **kwargs)
        sys.stdout = _DeadPipe()
        return change_plan

    monkeypatch.setattr(plan_mod, "build_plan", build_then_stdout_gone)
    args = ["provision", "--port", "/dev/ttyFAKE0", "--yes"]

    result = invoke(runner, [*args, "--json"] if json_output else args, env)

    assert result.exit_code != 0
    assert iface.localNode.written_sections == []
    assert _rows(env) == []


def _run_with_dead_pipe(
    args: list[str], *, stream: str, cwd: Path
) -> subprocess.CompletedProcess[bytes]:
    """Run ``mesh`` in a real process whose ``stream`` is a pipe nobody reads."""
    read_end, write_end = os.pipe()
    os.close(read_end)
    env = {
        **os.environ,
        "PYTHONPATH": str(_SRC),
        "HOME": str(cwd),
        "XDG_CACHE_HOME": str(cwd / "cache"),
        "HTTPS_PROXY": "http://127.0.0.1:9",
    }
    pipes: dict[str, Any] = (
        {"stderr": write_end, "stdout": subprocess.PIPE}
        if stream == "stderr"
        else {"stdout": write_end, "stderr": subprocess.PIPE}
    )
    try:
        return subprocess.run(
            [sys.executable, "-c", "from meshprovision.cli.main import cli; cli()", *args],
            env=env,
            cwd=cwd,
            timeout=120,
            check=False,
            **pipes,
        )
    finally:
        os.close(write_end)


def test_a_real_process_whose_result_goes_to_a_dead_stderr_fails(
    tmp_path: Path, empty_ods: Path
) -> None:
    """``db list`` prints its result on STDERR: losing it is a failure, not exit 0."""
    proc = _run_with_dead_pipe(
        ["--non-interactive", "--db-path", str(empty_ods), "db", "list"],
        stream="stderr",
        cwd=tmp_path,
    )

    assert proc.returncode == 1


def test_a_real_process_with_a_dead_stderr_but_its_data_on_stdout_exits_cleanly(
    tmp_path: Path, empty_ods: Path
) -> None:
    proc = _run_with_dead_pipe(
        ["--non-interactive", "--db-path", str(empty_ods), "db", "list", "--json"],
        stream="stderr",
        cwd=tmp_path,
    )

    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {"nodes": []}


def test_a_real_process_whose_json_cannot_be_written_fails_without_a_traceback(
    tmp_path: Path, empty_ods: Path
) -> None:
    proc = _run_with_dead_pipe(
        ["--non-interactive", "--db-path", str(empty_ods), "db", "list", "--json"],
        stream="stdout",
        cwd=tmp_path,
    )

    assert proc.returncode == 1
    assert proc.stderr.decode() == "BrokenPipeError: [Errno 32] Broken pipe\n"

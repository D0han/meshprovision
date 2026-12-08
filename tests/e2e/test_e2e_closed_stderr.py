"""A closed STDERR fails reports printed there and refuses every prompt.

Operator lines are dropped once STDERR is gone (``cli/streams.py``), so a
write in progress always finishes. Two things must not be dropped silently:
a command whose *result* is printed on STDERR, which must still exit non-zero,
and a confirmation, prompt or choice, which would otherwise ask into
``/dev/null`` and still read a typed answer.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.cli.common import CliContext
from meshprovision.db import ods
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import ManagementMode
from meshprovision.errors import ExitCode
from tests.e2e.conftest import FakeMeshInterface, db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_PORT = ("--port", "/dev/ttyFAKE0")


class _DeadPipe(io.StringIO):
    """A stream whose reader went away: every write is a broken pipe."""

    def write(self, _s: str) -> int:
        raise BrokenPipeError(32, "Broken pipe")

    def flush(self) -> None:
        """Nothing is buffered here; CliRunner flushes on its way out."""


@pytest.fixture
def dead_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    """Close STDERR as soon as the command's context exists."""
    real_build = CliContext.build.__func__  # type: ignore[attr-defined]

    def build(cls: type[CliContext], **kwargs: Any) -> CliContext:
        ctx: CliContext = real_build(cls, **kwargs)
        # Not monkeypatch: CliRunner restores its own sys.stderr on exit.
        sys.stderr = _DeadPipe()
        return ctx

    monkeypatch.setattr(CliContext, "build", classmethod(build))


@pytest.mark.usefixtures("dead_stderr")
@pytest.mark.parametrize(
    "args",
    [
        ["db", "list"],
        ["admin", "list"],
        ["db", "verify"],
        ["template", "validate"],
        ["init"],
    ],
    ids=["db-list", "admin-list", "db-verify", "template-validate", "init"],
)
def test_a_result_printed_on_a_closed_stderr_fails_the_command(
    runner: CliRunner, env: dict[str, str], args: list[str]
) -> None:
    result = invoke(runner, args, env)

    assert result.exit_code == ExitCode.ERROR


@pytest.mark.usefixtures("dead_stderr")
@pytest.mark.parametrize(
    "args",
    [["db", "list", "--json"], ["admin", "list", "--json"], ["db", "verify", "--json"]],
    ids=["db-list", "admin-list", "db-verify"],
)
def test_the_json_document_on_stdout_still_succeeds_with_a_closed_stderr(
    runner: CliRunner, env: dict[str, str], args: list[str]
) -> None:
    result = invoke(runner, args, env)

    assert result.exit_code == 0
    assert result.stdout.startswith("{")


@pytest.mark.usefixtures("dead_stderr")
def test_an_adopt_dry_run_report_on_a_closed_stderr_fails(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["adopt", *_PORT, "--dry-run"], env)

    assert result.exit_code == ExitCode.ERROR


@pytest.mark.usefixtures("dead_stderr")
def test_a_peers_report_without_apply_on_a_closed_stderr_fails(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["peers", *_PORT], env)

    assert result.exit_code == ExitCode.ERROR


@pytest.mark.usefixtures("dead_stderr")
def test_a_provision_confirmation_on_a_closed_stderr_refuses_a_typed_yes(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["--interactive", "provision", *_PORT], env, input="y\n")

    assert result.exit_code == ExitCode.PROVISIONING
    assert iface.localNode.written_sections == []
    assert not ods.load_database(Path(env["MESHPROVISION_DB_PATH"])).nodes


@pytest.mark.usefixtures("dead_stderr")
def test_a_db_forget_confirmation_on_a_closed_stderr_refuses_a_typed_yes(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    db_path = seed_db(nodes=[NodeRecord(node_id="deadbe01", management=ManagementMode.TEMPLATE)])
    before = db_fingerprint(db_path)

    result = invoke(runner, ["--interactive", "db", "forget", "deadbe01"], env, input="y\n")

    # The prompt is this run's first STDERR line, so writing it fails outright
    # (exit 1) before any answer is read; after a dropped line it is exit 5.
    assert result.exit_code == ExitCode.ERROR
    assert db_fingerprint(db_path) == before


@pytest.mark.usefixtures("dead_stderr")
def test_yes_still_finishes_a_provision_with_a_closed_stderr(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    """No prompt is involved: the write window stays non-fatal."""
    iface = bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["provision", *_PORT, "--yes"], env)

    assert result.exit_code == 0
    assert iface.localNode.written_sections[-1] == "security"
    assert [
        row["node_id"] for row in ods.load_database(Path(env["MESHPROVISION_DB_PATH"])).nodes
    ] == ["deadbe01"]

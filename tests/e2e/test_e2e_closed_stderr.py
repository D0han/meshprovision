"""A closed STDERR fails reports printed there and refuses every prompt.

Operator lines are dropped once STDERR is gone (``cli/streams.py``), so a
write in progress always finishes. Two things must not be dropped silently:
a command whose *result* is printed on STDERR, which must still exit non-zero,
and a confirmation, prompt or choice, which would otherwise ask into
``/dev/null`` and still read a typed answer.
"""

from __future__ import annotations

import errno
import io
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

from meshprovision.cli.common import CliContext
from meshprovision.db import ods
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, KeyType, ManagementMode
from meshprovision.errors import ExitCode
from tests.e2e.conftest import FakeMeshInterface, db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair
    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_PORT = ("--port", "/dev/ttyFAKE0")


class _DeadStream(io.StringIO):
    """A stream that can no longer be written: every write raises ``error``."""

    def __init__(self, error: OSError) -> None:
        super().__init__()
        self._error = error

    def write(self, _s: str) -> int:
        raise self._error

    def flush(self) -> None:
        """Nothing is buffered here; CliRunner flushes on its way out."""


_DEAD_ERRORS: Final[dict[str, OSError]] = {
    # The reader went away (`2>&1 | head`).
    "broken-pipe": BrokenPipeError(errno.EPIPE, "Broken pipe"),
    # The terminal went away (a dropped SSH session).
    "eio": OSError(errno.EIO, "Input/output error"),
}


@pytest.fixture(params=sorted(_DEAD_ERRORS))
def dead_stderr(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    """Close STDERR as soon as the command's context exists."""
    real_build = CliContext.build.__func__  # type: ignore[attr-defined]
    error = _DEAD_ERRORS[request.param]

    def build(cls: type[CliContext], **kwargs: Any) -> CliContext:
        ctx: CliContext = real_build(cls, **kwargs)
        # Not monkeypatch: CliRunner restores its own sys.stderr on exit.
        sys.stderr = _DeadStream(error)
        return ctx

    monkeypatch.setattr(CliContext, "build", classmethod(build))


@pytest.mark.usefixtures("dead_stderr")
@pytest.mark.parametrize(
    "args",
    [
        ["db", "list"],
        ["fleet", "list"],
        ["fleet", "firmware"],
        ["dm", "show", "deadbe01"],
        ["admin", "list"],
        ["db", "verify"],
        ["db", "renumber"],
        ["template", "validate"],
        ["init"],
    ],
    ids=[
        "db-list",
        "fleet-list",
        "fleet-firmware",
        "dm-show",
        "admin-list",
        "db-verify",
        "db-renumber-list",
        "template-validate",
        "init",
    ],
)
def test_a_result_printed_on_a_closed_stderr_fails_the_command(
    runner: CliRunner, env: dict[str, str], args: list[str]
) -> None:
    result = invoke(runner, args, env)

    assert result.exit_code == ExitCode.ERROR


@pytest.mark.usefixtures("dead_stderr")
@pytest.mark.parametrize(
    "args",
    [
        ["db", "list", "--json"],
        ["admin", "list", "--json"],
        ["db", "verify", "--json"],
        ["db", "renumber", "--json"],
    ],
    ids=["db-list", "admin-list", "db-verify", "db-renumber-list"],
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


@pytest.mark.usefixtures("dead_stderr")
def test_a_db_list_of_a_seeded_database_on_a_closed_stderr_fails(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """The table branch, not only the "No nodes found." one."""
    seed_db(nodes=[NodeRecord(node_id="deadbe01", management=ManagementMode.TEMPLATE)])

    result = invoke(runner, ["db", "list"], env)

    assert result.exit_code == ExitCode.ERROR


@pytest.mark.usefixtures("dead_stderr")
@pytest.mark.parametrize("command", ["list", "firmware"])
def test_a_fleet_table_on_a_closed_stderr_fails_the_command(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], command: str
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", fleet="town")])

    result = invoke(runner, ["fleet", command], env)

    assert result.exit_code == ExitCode.ERROR


@pytest.mark.usefixtures("dead_stderr")
def test_a_refusal_keeps_its_exit_code_with_a_closed_stderr(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """The error line is dropped; the exit code still says what kind of error it was."""
    seed_db(nodes=[NodeRecord(node_id="deadbe01", management=ManagementMode.TEMPLATE)])

    result = invoke(runner, ["db", "forget", "cafe0002", "--yes"], env)

    assert result.exit_code == ExitCode.DATASOURCE


@pytest.mark.usefixtures("dead_stderr")
def test_peers_apply_finishes_with_a_closed_stderr(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
) -> None:
    seed_db(
        nodes=[NodeRecord(node_id="cafe0002", management=ManagementMode.TEMPLATE)],
        keys=[
            KeyRecord.from_material(
                "cafe0002", KeyType.ADMIN_PUBLIC, keypair.public, origin=KeyOrigin.GENERATED
            )
        ],
    )
    device = bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["peers", *_PORT, "--apply"], env)

    assert result.exit_code == 0
    assert device.peer_calls


@pytest.mark.usefixtures("dead_stderr")
def test_an_adopt_dry_run_json_on_a_closed_stderr_succeeds(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    """The document is on STDOUT, so the dropped report lines do not matter."""
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["adopt", *_PORT, "--dry-run", "--json"], env)

    assert result.exit_code == 0
    assert result.stdout.startswith("{")

"""Messages that say what to do: a node typed by its long name, a typing error, an empty database.

None of them changes an exit code or STDOUT, and nothing acts on a suggestion.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from meshprovision.db.nodes import NodeRecord
from meshprovision.errors import ExitCode
from tests.e2e.conftest import db_fingerprint, invoke

if TYPE_CHECKING:
    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_NODES = (
    NodeRecord(node_id="deadbe01", short_name="HT01", long_name="Hilltop"),
    NodeRecord(node_id="deadbe0a", short_name="GW0A", long_name="Gateway"),
)
_GUESS = "Did you mean deadbe01 (Hilltop)?"
_LIST = "`mesh db list` shows the ids"
_ASK = ("dm", "ask", "deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run")


@pytest.mark.parametrize(
    "argv",
    [
        ("dm", "ask", "Hilltop", "ver", "--gateway", "deadbe0a", "--dry-run"),
        ("dm", "show", "hilltop"),
        ("fleet", "set", "Hiltop", "--fleet", "hills"),
        ("status", "--node", "HT0"),
        ("health", "Hilltop"),
        ("db", "forget", "Hilltop", "--yes"),
        ("remote", "diff", "Hilltop", "--gateway", "deadbe0a", "--dry-run"),
    ],
)
def test_a_node_typed_by_its_long_name_or_a_part_is_answered_with_its_id(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], argv: tuple[str, ...]
) -> None:
    before = db_fingerprint(seed_db(nodes=_NODES))

    result = invoke(runner, argv, env)

    said = " ".join(result.stderr.split())
    assert result.exit_code == ExitCode.CONFIG
    assert result.stdout == ""
    assert "Cannot parse node id" in said
    assert "8 hex digits such as deadbe01" in said
    assert _GUESS in said
    assert _LIST in said
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before


@pytest.mark.parametrize(
    "argv",
    [
        ("fleet", "add", "Hilltop"),
        ("fleet", "add", "HT01"),
        ("db", "renumber", "deadbe01", "Hilltop"),
        ("db", "renumber", "deadbe01", "GW0A"),
        ("adopt", "--from-backup", __file__, "--node-id", "HT01"),
    ],
)
def test_the_id_of_a_new_node_is_not_guessed(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], argv: tuple[str, ...]
) -> None:
    seed_db(nodes=_NODES)

    result = invoke(runner, argv, env)

    assert result.exit_code == ExitCode.CONFIG
    assert "8 hex digits" in " ".join(result.stderr.split())
    assert "and no name" in " ".join(result.stderr.split())
    assert "Did you mean" not in result.stderr


def test_without_a_readable_database_the_name_is_only_refused(
    runner: CliRunner, env: dict[str, str]
) -> None:
    path = Path(env["MESHPROVISION_DB_PATH"])
    for spoil in (lambda: path.write_bytes(b"no spreadsheet"), path.unlink):
        spoil()

        result = invoke(runner, ("dm", "show", "Hilltop"), env)

        assert result.exit_code == ExitCode.CONFIG
        assert "Cannot parse node id: 'Hilltop'" in result.stderr
        assert "Did you mean" not in result.stderr
        assert not path.exists() or path.read_bytes() == b"no spreadsheet"


def test_the_suggestion_names_the_database_that_was_given(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path
) -> None:
    other = tmp_path / "other.ods"
    other.write_bytes(seed_db(nodes=_NODES).read_bytes())

    result = invoke(runner, ("--db-path", str(other), "dm", "show", "Hilltop"), env)

    assert f"mesh --db-path {other} db list" in " ".join(result.stderr.split())


@pytest.mark.parametrize(
    ("argv", "code"),
    [
        (("db", "forget", "deadbe0", "--yes"), ExitCode.DATASOURCE),
        (("db", "renumber", "deadbe0", "cafe0001", "--yes"), ExitCode.DATASOURCE),
        (("fleet", "set", "be01", "--fleet", "hills", "--yes"), ExitCode.DATASOURCE),
    ],
)
def test_an_id_the_database_does_not_have_leads_to_the_closest(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    argv: tuple[str, ...],
    code: ExitCode,
) -> None:
    before = db_fingerprint(seed_db(nodes=_NODES))

    result = invoke(runner, argv, env)

    assert result.exit_code == code
    assert "not found in database" in result.stderr
    assert "deadbe01 (Hilltop)" in result.stderr
    assert "mesh db list" in result.stderr
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before


def test_a_refused_command_to_an_unknown_node_names_the_closest_on_stderr(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=_NODES)
    argv = ["dm", "ask", "be01", "ver", "--gateway", "deadbe0a", "--dry-run"]

    text = invoke(runner, argv, env)
    document = invoke(runner, [*argv, "--json"], env)

    assert text.exit_code == document.exit_code == ExitCode.PROVISIONING
    assert text.stderr == (
        f"Hint: !0000be01 is not in the database. {_GUESS} "
        "`mesh db list` shows the ids the database has.\n"
    )
    assert "Did you mean" not in text.stdout
    assert document.stderr == ""


def test_an_archived_node_is_not_answered_with_another_one(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    gone = NodeRecord(node_id="deadbe02", archived_at=datetime(2026, 1, 1, tzinfo=UTC))
    seed_db(nodes=[*_NODES, gone])

    result = invoke(runner, ("dm", "ask", "deadbe02", *_ASK[3:]), env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "archived" in result.stdout
    assert result.stderr == ""


def test_a_known_node_that_is_refused_gets_no_such_hint(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=_NODES)

    result = invoke(runner, _ASK, env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert result.stderr == ""


@pytest.mark.parametrize(
    ("typed", "guess"), [("vre", "ver"), ("!otta", "ota"), ("direct", "directs"), ("reboot", None)]
)
def test_a_mistyped_command_is_answered_with_the_closest(
    runner: CliRunner, env: dict[str, str], typed: str, guess: str | None
) -> None:
    result = invoke(runner, ("dm", "ask", "deadbe01", typed, *_ASK[4:]), env)

    assert result.exit_code == ExitCode.CONFIG
    assert "is not one of 'ver', 'help', 'ota', 'directs'." in result.stderr
    assert ("Did you mean" in result.stderr) is (guess is not None)
    if guess is not None:
        assert f"Did you mean {guess!r}?" in result.stderr


@pytest.mark.parametrize(
    "argv", [("fleet", "list"), ("fleet", "firmware"), ("db", "list"), ("status",)]
)
def test_an_empty_database_leads_to_adding_a_node(
    runner: CliRunner, env: dict[str, str], argv: tuple[str, ...]
) -> None:
    result = invoke(runner, argv, env)
    document = invoke(runner, [*argv, "--json"], env)

    assert result.exit_code == ExitCode.OK
    for command in ("mesh provision", "mesh adopt", "mesh fleet add"):
        assert f"`{command}`" in result.stderr
        assert command not in result.stdout
        assert command not in document.output


def test_a_missing_package_is_told_without_an_errno(runner: CliRunner, env: dict[str, str]) -> None:
    result = invoke(runner, ("ota", "inspect", "package.zip"), env)

    assert result.exit_code == ExitCode.CONFIG
    assert result.stderr == "package.zip: could not be read: No such file or directory\n"


@pytest.mark.usefixtures("fake_ble_devices")
def test_with_two_ports_and_nobody_to_ask_both_are_named(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    fake_serial_ports: Callable[..., None],
) -> None:
    fake_serial_ports("/dev/ttyACM0", "/dev/ttyACM1")

    result = invoke(runner, ("provision", "--dry-run"), env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert bus.connections == []
    assert "/dev/ttyACM0" in result.stderr
    assert "/dev/ttyACM1" in result.stderr
    assert "Pass --port with one of them" in result.stderr

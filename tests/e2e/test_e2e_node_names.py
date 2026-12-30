"""A node typed by its short name: which one it is, what is refused, and what is suggested."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

from meshprovision.cli import node_names
from meshprovision.cli.common import CliContext, pass_cli
from meshprovision.cli.dm import dm_show
from meshprovision.cli.main import cli
from meshprovision.cli.next_steps import command_again, print_next
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.ods import OdsDatabase
from meshprovision.errors import ExitCode, SettingsError
from meshprovision.hints import Hint, mesh_line
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.test_e2e_dm_seed import _node
from tests.hint_lines import next_commands, nodes_meant

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_THEN: Final = datetime(2026, 12, 1, tzinfo=UTC)
_HOSTILE: Final = "a\u202eb`mesh"
_NAMES: Final = {
    "deadbe01": "HILL",
    "deadbe02": "mill",
    "deadbe03": "MILL",
    "deadbe04": "a b",
    "deadbe05": "be01",
    "deadbe06": "deadbe01",
    "deadbe07": "TWIN",
    "deadbe09": "-rf",
    "deadbe0a": "BASE",
    "deadbe0b": "$(x)",
    "deadbe0c": "",
    "deadbe0d": "\U0001f99a",
    "deadbe0e": _HOSTILE,
    "deadbe0f": "zażó",
}
_ARCHIVED: Final = {"deadbe08": "twin", "deadbe10": "GONE"}

Run = Callable[..., "Result"]


@pytest.fixture
def book(seed_db: Callable[..., Path]) -> Path:
    active = [_node(node, name) for node, name in _NAMES.items()]
    gone = [
        NodeRecord(node_id=node, short_name=name, archived_at=_THEN)
        for node, name in _ARCHIVED.items()
    ]
    return seed_db(nodes=[*active, *gone])


@pytest.fixture
def run(runner: CliRunner, env: dict[str, str], book: Path) -> Run:
    return lambda *argv, **more: invoke(runner, argv, env, **more)


def _said(result: Result) -> str:
    return " ".join(result.stderr.split())


@pytest.mark.parametrize("typed", ["HILL", "hill"])
def test_a_name_is_resolved_and_said_once(run: Run, typed: str) -> None:
    named = run("dm", "show", typed)
    by_id = run("dm", "show", "deadbe01")

    assert named.exit_code == by_id.exit_code
    assert named.stdout == by_id.stdout
    hints = by_id.stderr.replace(" deadbe01 ", " HILL ")  # the id was typed there, so it stays
    assert named.stderr == f"Node name '{typed}' is !deadbe01.\n{hints}"


def test_what_reads_as_an_id_is_never_a_name(run: Run, book: Path) -> None:
    before = db_fingerprint(book)

    other = run("db", "forget", "deadbe01")
    short = run("db", "forget", "be01", "--yes")

    assert "Archive !deadbe01?" in _said(other)  # not deadbe06, which has that for its name
    assert "Node name" not in other.stderr + short.stderr
    assert "!0000be01" in short.stderr
    assert db_fingerprint(book) == before


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("Mill", "The name 'Mill' is used by 2 nodes: !deadbe02, !deadbe03; use the id."),
        ("TWIN", "The name 'TWIN' is used by 2 nodes: !deadbe07, !deadbe08 (archived); use the"),
        ("GONE", "The name 'GONE' is that of !deadbe10, which is archived; use the id."),
    ],
)
@pytest.mark.parametrize("argv", [("dm", "record"), ("fleet", "set", "HILL", "--watch", "quiet")])
def test_a_name_that_does_not_say_which_node_changes_nothing(
    run: Run, book: Path, argv: tuple[str, ...], typed: str, said: str
) -> None:
    before = db_fingerprint(book)

    result = run(*argv, typed)

    assert result.exit_code == ExitCode.CONFIG
    assert said in _said(result)
    assert result.stdout == ""
    assert db_fingerprint(book) == before


@pytest.mark.parametrize(
    "argv",
    [
        ("dm", "seed", "HILL", "deadbe0a", "--gateway", "deadbe07", "--dry-run"),
        ("dm", "seed", "deadbe0a", "hill", "--gateway", "deadbe07", "--dry-run"),
        ("dm", "seed-stop", "HILL", "--gateway", "deadbe0a", "--transmit"),
        ("dm", "install", "HILL", "--gateway", "deadbe0a", "--transmit"),
        ("dm", "install", "deadbe0a", "--gateway", "HILL", "--dry-run"),
        ("db", "forget", "HILL", "--yes"),
        ("db", "renumber", "HILL", "cafe0001", "--force", "--yes"),
        ("db", "renumber", "HILL"),
    ],
)
def test_a_command_that_takes_ids_only_changes_nothing_by_a_name(
    run: Run, book: Path, argv: tuple[str, ...]
) -> None:
    before = db_fingerprint(book)

    result = run(*argv)

    assert db_fingerprint(book) == before

    assert result.exit_code == ExitCode.CONFIG
    assert "For this command a node is named by its id, 8 hex digits" in _said(result)
    assert "Did you mean deadbe01" in _said(result)
    assert "Node name" not in result.stderr


def test_the_name_of_the_program_does_not_open_a_command_about_firmware(
    runner: CliRunner, env: dict[str, str], book: Path
) -> None:
    assert book.is_file()
    argv = ["dm", "install", "HILL", "--gateway", "deadbe0a", "--dry-run"]

    result = runner.invoke(cli, argv, env=env, prog_name="my mesh")

    assert result.exit_code == ExitCode.CONFIG
    assert "For this command a node is named by its id" in _said(result)


def test_the_name_of_the_program_is_not_in_a_repeated_command(
    runner: CliRunner, env: dict[str, str], book: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert book.is_file()

    def _again(ctx: CliContext, **_: Any) -> None:
        print_next(ctx, [Hint("Again:", command_again())])

    monkeypatch.setattr(dm_show, "callback", pass_cli(_again))

    result = runner.invoke(cli, ["dm", "show", "deadbe0a"], env=env, prog_name="my mesh")
    misplaced = runner.invoke(cli, ["dm", "show", "--no-cache"], env=env, prog_name="my mesh")

    assert next_commands(result.stderr) == ["mesh dm show deadbe0a"]
    assert 'as in "mesh --no-cache dm show"' in _said(misplaced)


_CLOSE: Final = "Hint: !0000be01 is not in the database. Did you mean deadbe05"


@pytest.mark.parametrize(
    "argv",
    [
        ("dm", "import", "be01", "ver", "-"),
        ("dm", "show", "be01"),
        ("dm", "progress", "be01"),
        ("dm", "listen", "--gateway", "be01", "--port", "/dev/none"),
        ("health", "be01", "--no-fetch"),
        ("network", "impact", "be01", "--no-fetch", "--region", "PL"),
        ("remote", "diff", "be01", "--dry-run"),
        ("remote", "diff", "deadbe0a", "--gateway", "be01", "--dry-run"),
        ("status", "--node", "be01"),
    ],
)
def test_a_name_that_reads_as_the_id_of_no_node_is_pointed_out(
    run: Run, seed_db: Callable[..., Path], monkeypatch: pytest.MonkeyPatch, argv: tuple[str, ...]
) -> None:
    seed_db(nodes=[_node("deadbe0a", "BASE"), _node("deadbe05", "be01")])
    # Said before a website is asked, which a test may not do.
    monkeypatch.setattr("meshprovision.cli.status._build_options", _stop)

    result = run(*argv, input="Version 1")
    known = run(*("deadbe05" if word == "be01" else word for word in argv), input="Version 1")

    assert result.stderr.count(_CLOSE) == 1, result.stderr
    assert "is not in the database" not in known.stderr
    if argv[:2] == ("dm", "import"):
        assert "Stored as 0000be01-" in result.stderr


def _stop(*_: object, **__: object) -> None:
    raise SettingsError("stopped")


def test_an_id_that_no_node_comes_close_to_is_only_pointed_out_where_that_helps(run: Run) -> None:
    stored = run("dm", "import", "77777777", "ver", "-", input="Version 1")
    judged = run("health", "77777777", "--no-fetch")

    assert "Hint: !77777777 is not in the database." in stored.stderr
    assert "Hint: !77777777" not in judged.stderr


def test_without_a_database_a_reply_is_stored_without_a_word_about_the_node(
    run: Run, book: Path
) -> None:
    book.unlink()

    result = run("dm", "import", "be01", "ver", "-", input="Version 1")

    assert "Stored as 0000be01-" in result.stderr
    assert "is not in the database" not in result.stderr


def test_several_nodes_are_each_resolved_and_one_named_twice_is_one(run: Run) -> None:
    result = run("fleet", "set", "HILL", "BASE", "deadbe01", "hill", "--watch", "quiet", "--yes")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert result.stderr.count("Node name") == 2
    rows = json.loads(run("db", "list", "--json").stdout)["nodes"]
    assert {row["node_id"] for row in rows if row["watch"] == "quiet"} == {"deadbe01", "deadbe0a"}


def test_a_node_probed_by_name_and_by_id_is_listed_twice(run: Run) -> None:
    result = run("probe", "HILL", "deadbe01", "--gateway", "base")

    assert "Node name 'base' is !deadbe0a." in result.stderr
    assert "twice" in _said(result)


@pytest.mark.parametrize("typed", [_HOSTILE, "NO\x1b[31m\nBODY", "zz\u202e" * 400, ""])
def test_a_hostile_name_reaches_the_terminal_escaped(run: Run, typed: str) -> None:
    result = run("dm", "show", typed)

    assert result.exit_code == (ExitCode.OK if typed == _HOSTILE else ExitCode.CONFIG)
    assert not {"\x1b", "\u202e"} & set(result.output)
    if typed == _HOSTILE:
        assert result.stderr.startswith("Node name 'a\\u202eb`mesh' is !deadbe0e.\n")


def test_a_line_break_in_a_name_does_not_start_a_line(
    run: Run, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = NodeRecord(node_id="deadbe01", short_name="A\nrecorded: B")
    monkeypatch.setattr(node_names, "_read_rows", lambda _: (row,))

    result = run("dm", "show", row.short_name)

    assert result.stderr.startswith("Node name 'A\\x0arecorded: B' is !deadbe01.\n")


def test_a_database_that_cannot_be_read_leaves_the_old_error(
    run: Run, book: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _busy(*_: object, **__: object) -> None:
        raise PermissionError("in use")

    monkeypatch.setattr(OdsDatabase, "load", _busy)
    busy = run("dm", "show", "HILL")
    monkeypatch.undo()
    book.write_bytes(b"no spreadsheet")
    broken = run("dm", "show", "HILL")
    book.unlink()
    none = run("dm", "show", "HILL")

    for result in (busy, broken, none):
        assert result.exit_code == ExitCode.CONFIG
        assert "Cannot parse node id: 'HILL'" in result.stderr


def test_the_rows_are_read_once_and_no_file_is_written(
    run: Run, book: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads: list[Any] = []
    read = node_names._read_rows
    monkeypatch.setattr(node_names, "_read_rows", lambda ctx: reads.append(ctx) or read(ctx))
    before = {path: path.stat().st_mtime_ns for path in book.parent.iterdir()}

    result = run("fleet", "set", "HILL", "BASE", "nobody", "--watch", "quiet")

    assert result.exit_code == ExitCode.CONFIG
    assert len(reads) == 1
    assert {path: path.stat().st_mtime_ns for path in book.parent.iterdir()} == before


def test_every_command_that_is_suggested_means_the_same_nodes(run: Run, book: Path) -> None:
    done = run("fleet", "set", *_NAMES, "--watch", "critical", "--yes")
    assert done.exit_code == ExitCode.OK, done.stderr

    text = run("next", "--all").stderr
    items = json.loads(run("next", "--json").stdout)["items"]

    lines = [line.strip() for line in text.splitlines() if line.startswith("      mesh ")]
    commands = [item["command"] for item in items if item["command"]]
    assert len(lines) == len(commands)
    for line, command in zip(lines, commands, strict=True):
        assert nodes_meant(line, book) == nodes_meant(command, book)
    [health] = [line for line in lines if line.startswith("mesh health")]
    assert set(health.split()[2:]) - {"--no-fetch"} == {
        "BASE" if node == "deadbe0a" else "HILL" if node == "deadbe01" else node for node in _NAMES
    }
    assert "HILL" not in json.dumps(commands)


def test_a_hint_keeps_an_id_that_was_typed_and_takes_the_new_name_of_a_node(
    runner: CliRunner, env: dict[str, str], book: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _rename(ctx: CliContext, *, node_id: NodeId, json_output: bool) -> None:
        assert not json_output
        with ctx.open_database(for_write=True) as db:
            db.nodes.upsert(db.nodes.get(node_id).with_updates(short_name="PEAK"))
            db.db.save()
        shown = (command_again(), mesh_line("dm", "show", node_id.hex))
        print_next(ctx, [Hint("Again:", line) for line in shown])

    monkeypatch.setattr(dm_show, "callback", pass_cli(_rename))

    by_name = invoke(runner, ["dm", "show", "HILL"], env)
    by_id = invoke(runner, ["dm", "show", "!deadbe01"], env)

    assert next_commands(by_name.stderr) == ["mesh dm show PEAK", "mesh dm show PEAK"]
    assert next_commands(by_id.stderr) == ["mesh dm show '!deadbe01'", "mesh dm show PEAK"]

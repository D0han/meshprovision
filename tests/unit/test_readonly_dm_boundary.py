"""Of ``mesh dm`` only ``cli/dm_transmit.py`` sends; the rest names no way to a radio.

``cli/dm_record.py`` alone writes the database, from replies that are stored. No module of
``mesh dm`` but the sending ones may name a way to a radio or the network.
This is about the module's own names and imports: the health store it reads loads the
meshtastic library in turn, as for every ``mesh`` command.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

import click
import pytest

from meshprovision.cli.dm_ask import dm_ask
from meshprovision.remote.dm_plan import COMMAND_REPLIES
from tests.library_sends import library_functions, mesh_senders
from tests.unit.test_remote_write_free import (
    _FORBIDDEN_IDENTIFIERS,
    _identifiers,
    _imported,
    _matches,
    _tree,
)

pytestmark = pytest.mark.unit

_PACKAGE: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "meshprovision"
CLI_DM: Final[Path] = _PACKAGE / "cli" / "dm.py"
CLI_ASK: Final[Path] = _PACKAGE / "cli" / "dm_ask.py"
CLI_SEED: Final[Path] = _PACKAGE / "cli" / "dm_seed.py"
CLI_CONFIRM: Final[Path] = _PACKAGE / "cli" / "dm_seed_confirm.py"
CLI_SEED_LOG: Final[Path] = _PACKAGE / "cli" / "dm_seed_log.py"
CLI_INSTALL: Final[Path] = _PACKAGE / "cli" / "dm_install.py"
CLI_INSTALL_LOG: Final[Path] = _PACKAGE / "cli" / "dm_install_log.py"
CLI_TRANSMIT: Final[Path] = _PACKAGE / "cli" / "dm_transmit.py"
CLI_GATEWAY_LINK: Final[Path] = _PACKAGE / "cli" / "gateway_link.py"
CLI_PROGRESS: Final[Path] = _PACKAGE / "cli" / "dm_progress.py"
CLI_RECORD: Final[Path] = _PACKAGE / "cli" / "dm_record.py"
CLI_RECORDING: Final[Path] = _PACKAGE / "cli" / "recording.py"
CLI_LEARNING: Final[Path] = _PACKAGE / "cli" / "learning.py"
CLI_LEARNED: Final[Path] = _PACKAGE / "cli" / "db_learned.py"
CLI_DM_NEXT: Final[Path] = _PACKAGE / "cli" / "dm_next.py"
CLI_NEXT_STEPS: Final[Path] = _PACKAGE / "cli" / "next_steps.py"
CLI_INPUTS: Final[Path] = _PACKAGE / "cli" / "dm_inputs.py"
CLI_TODO: Final[Path] = _PACKAGE / "cli" / "todo.py"
CLI_TODO_FACTS: Final[Path] = _PACKAGE / "cli" / "todo_facts.py"

_TRANSPORT: Final[frozenset[str]] = _FORBIDDEN_IDENTIFIERS | {
    "transport_options",
    "connected_with_progress",
    "resolve_backend",
    "select_backend",
    "close_interface",
    "http_client",
    "getattr",
    "__import__",
    "eval",
    "exec",
}

_ALLOWED_IMPORTS: Final[tuple[str, ...]] = (
    "__future__",
    "collections.abc",
    "contextlib",
    "difflib",
    "os",
    "pathlib",
    "sys",
    "typing",
    "click",
    "meshprovision.cli.common",
    "meshprovision.cli.db_discard",
    "meshprovision.cli.dm_options",
    "meshprovision.cli.dm_next",  # names no transport either, see below
    "meshprovision.cli.dm_record",  # the same; the only one to write the database
    "meshprovision.cli.dm_seed_log",  # names no transport either, see below
    "meshprovision.cli.help_format",
    "meshprovision.cli.known_nodes",  # names no transport and only reads the rows, see below
    "meshprovision.cli.streams",
    "meshprovision.dm.autorecord",
    "meshprovision.dm.anonymise",
    "meshprovision.dm.parse",
    "meshprovision.dm.store",
    "meshprovision.errors",
    "meshprovision.nodeid",
    "meshprovision.termsafe",
)
"""An allow-list, so a transport, ``socket`` or ``importlib`` fails by being absent."""


def test_the_dm_commands_name_no_device_transport_or_send_api() -> None:
    assert _identifiers(_tree(CLI_DM)) & _TRANSPORT == set()


@pytest.mark.parametrize("module", ["known_nodes", "node_names"])
def test_what_looks_nodes_up_names_no_transport_and_saves_nothing(module: str) -> None:
    named = _identifiers(_tree(_PACKAGE / "cli" / f"{module}.py"))

    assert named & (_TRANSPORT | {"save", "upsert", "for_write", "open_database"}) == set()


def test_the_dm_commands_import_only_what_they_use_today() -> None:
    offending = [
        name
        for name in _imported(_tree(CLI_DM))
        if not any(_matches(name, allowed) for allowed in _ALLOWED_IMPORTS)
    ]
    assert offending == []


@pytest.mark.parametrize("path", [CLI_ASK, CLI_SEED, CLI_INSTALL])
def test_ask_seed_and_install_themselves_only_declare_the_transport_options(path: Path) -> None:
    """They hand them on; what connects and sends is ``transmit_command``."""
    names = _identifiers(_tree(path))

    assert names & _TRANSPORT == {"transport_options"}


@pytest.mark.parametrize(
    "path",
    [
        CLI_CONFIRM,
        CLI_SEED_LOG,
        CLI_INSTALL_LOG,
        CLI_PROGRESS,
        CLI_RECORD,
        CLI_RECORDING,
        CLI_LEARNING,
        CLI_LEARNED,
        CLI_DM_NEXT,
        CLI_NEXT_STEPS,
        CLI_INPUTS,
        CLI_TODO,
        CLI_TODO_FACTS,
    ],
)
def test_the_helpers_of_seed_and_install_name_no_transport(path: Path) -> None:
    assert _identifiers(_tree(path)) & _TRANSPORT == set()


def test_every_way_to_send_goes_through_the_one_place_that_confirms() -> None:
    """Only ``run_command`` calls ``transmit_command``, and right after the question."""
    callers = [
        (path.relative_to(_PACKAGE).as_posix(), function.name)
        for path in _PACKAGE.rglob("*.py")
        for function in ast.walk(_tree(path))
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("transmit_command")
    ]
    assert callers == [("cli/dm_ask.py", "run_command")]

    [sending] = [
        node
        for node in ast.walk(_function(CLI_ASK, "run_command"))
        if isinstance(node, ast.If) and "transmit_command(" in ast.unparse(node)
    ]
    question = sending.body[0]
    assert isinstance(question, ast.If)
    assert ast.unparse(question.test) == "command is DmCommand.SEED"
    assert ast.unparse(question.body[0]).startswith("confirm_seed(")
    [other] = question.orelse
    assert isinstance(other, ast.If)
    assert ast.unparse(other.test) == "command is DmCommand.INSTALL"
    assert ast.unparse(other.body[0]).startswith("confirm_install(")


def test_the_confirmation_looks_at_nothing_that_could_answer_for_a_person() -> None:
    names = _identifiers(_tree(CLI_CONFIRM))

    assert names & {"assume_yes", "with_assume_yes", "confirm", "environ", "getenv"} == set()


_WAYS_TO_SEND: Final[frozenset[str]] = frozenset(
    {
        "sendData",
        "sendText",
        "sendAlert",
        "sendPosition",
        "sendTelemetry",
        "sendTraceRoute",
        "sendWaypoint",
        "deleteWaypoint",
        "_sendPacket",
        "_sendToRadio",
        "_sendToRadioImpl",
    }
)
"""The library's methods that hand over a packet, whatever it is."""


_NEVER_NAMED: Final[frozenset[str]] = frozenset(
    {"localNode", "ToRadio", "_sendToRadio", "_sendToRadioImpl", "sendHeartbeat"}
)


def _ways_to_send(tree: ast.AST) -> list[str]:
    """Return each one named, as an attribute or as a whole string, as for ``getattr``."""
    names = (
        node.attr if isinstance(node, ast.Attribute) else node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute | ast.Constant)
    )
    return [name for name in names if isinstance(name, str) and name in _WAYS_TO_SEND]


def test_two_calls_in_the_whole_package_send_a_packet() -> None:
    """One for a command, one for a question of ``mesh probe``: a third is deliberate."""
    named = [
        (path.relative_to(_PACKAGE).as_posix(), name)
        for path in sorted(_PACKAGE.rglob("*.py"))
        for name in _ways_to_send(_tree(path))
    ]
    assert named == [("cli/dm_transmit.py", "sendData"), ("cli/probe_transmit.py", "sendData")]


@pytest.mark.parametrize("name", sorted(_WAYS_TO_SEND))
def test_every_way_to_send_is_seen_also_by_its_name_as_text(name: str) -> None:
    assert name in library_functions()  # a renamed one would make the test above blind
    assert _ways_to_send(ast.parse(f"iface.{name}(1)")) == [name]
    assert _ways_to_send(ast.parse(f"getattr(iface, '{name}')(1)")) == [name]
    assert _ways_to_send(ast.parse(f"'It does not use {name}.'")) == []


def test_the_sending_module_names_no_other_way_to_send() -> None:
    names = _identifiers(_tree(CLI_TRANSMIT))

    assert names & mesh_senders() == {"sendData"}
    assert names & _NEVER_NAMED == set()


def test_what_the_two_senders_share_reads_the_gateway_and_sends_nothing() -> None:
    names = _identifiers(_tree(CLI_GATEWAY_LINK))

    assert names & (mesh_senders() | _WAYS_TO_SEND) == set()
    assert names & _NEVER_NAMED == {"localNode"}  # its settings are read


def _function(path: Path, name: str) -> ast.FunctionDef:
    return next(
        node
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.FunctionDef) and node.name == name
    )


def test_ask_checks_its_mode_before_anything_is_read() -> None:
    """``body[0]`` is the docstring."""
    asked, guard = _function(CLI_ASK, "dm_ask").body[1:3]

    assert ast.unparse(asked) == "asked = DmCommand(command)"
    assert ast.unparse(guard) == "require_mode(dry_run=dry_run, transmit=transmit)"


def test_ask_offers_only_commands_that_change_nothing() -> None:
    """A command added to ``DmCommand``, to read its replies, is not sent by that alone."""
    argument = next(param for param in dm_ask.params if param.name == "command")

    assert isinstance(argument.type, click.Choice)
    assert list(argument.type.choices) == ["ver", "help", "ota", "directs"]
    changing = {"seed", "seed-stop", "install"}
    assert {command.value for command in COMMAND_REPLIES} == {*argument.type.choices} | changing


def test_ask_opens_the_database_read_only() -> None:
    calls = [
        node
        for path in (CLI_ASK, CLI_SEED, CLI_INSTALL, CLI_TRANSMIT)
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "open_database"
    ]
    assert [(call.args, call.keywords) for call in calls] == [([], [])]


def test_only_the_recording_module_opens_the_database_to_write() -> None:
    writers = [
        path.name
        for path in sorted((_PACKAGE / "cli").glob("dm*.py"))
        if "for_write"
        in {
            keyword.arg
            for node in ast.walk(_tree(path))
            if isinstance(node, ast.Call)
            for keyword in node.keywords
        }
        or {"upsert", "save"} & _identifiers(_tree(path))
    ]
    assert writers == ["dm_record.py"]

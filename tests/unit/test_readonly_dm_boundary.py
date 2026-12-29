"""Only ``cli/dm_transmit.py`` sends; the rest of ``mesh dm`` names no way to a radio.

``import --record`` writes the database, so unlike ``mesh remote`` the module may name the
database's write API; what it must not name is any way to a radio or the network.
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
from tests.library_sends import mesh_senders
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
CLI_TRANSMIT: Final[Path] = _PACKAGE / "cli" / "dm_transmit.py"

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
    "os",
    "pathlib",
    "sys",
    "typing",
    "click",
    "meshprovision.cli.common",
    "meshprovision.cli.db_discard",
    "meshprovision.cli.help_format",
    "meshprovision.cli.streams",
    "meshprovision.db.fleets",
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


def test_the_dm_commands_import_only_what_they_use_today() -> None:
    offending = [
        name
        for name in _imported(_tree(CLI_DM))
        if not any(_matches(name, allowed) for allowed in _ALLOWED_IMPORTS)
    ]
    assert offending == []


def test_ask_itself_only_declares_the_transport_options() -> None:
    """It hands them on; what connects and sends is ``transmit_command``."""
    names = _identifiers(_tree(CLI_ASK))

    assert names & _TRANSPORT == {"transport_options"}


def test_one_call_in_the_whole_package_sends_a_text() -> None:
    calls = [
        path.relative_to(_PACKAGE).as_posix()
        for path in _PACKAGE.rglob("*.py")
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Attribute) and node.attr in {"sendData", "sendText"}
    ]
    assert calls == ["cli/dm_transmit.py"]


def test_the_sending_module_names_no_other_way_to_send() -> None:
    names = _identifiers(_tree(CLI_TRANSMIT))
    never = {"localNode"} | {"ToRadio", "_sendToRadio", "_sendToRadioImpl", "sendHeartbeat"}

    assert names & mesh_senders() == {"sendData"}
    assert names & never == {"localNode"}  # its settings are read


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
    assert ast.unparse(guard) == "_require_mode(dry_run=dry_run, transmit=transmit)"


def test_ask_offers_only_commands_that_change_nothing() -> None:
    """A command added to ``DmCommand``, to read its replies, is not sent by that alone."""
    argument = next(param for param in dm_ask.params if param.name == "command")

    assert isinstance(argument.type, click.Choice)
    assert list(argument.type.choices) == ["ver", "help", "ota", "directs"]
    assert {command.value for command in COMMAND_REPLIES} == {*argument.type.choices}


def test_ask_opens_the_database_read_only() -> None:
    calls = [
        node
        for path in (CLI_ASK, CLI_TRANSMIT)
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "open_database"
    ]
    assert [(call.args, call.keywords) for call in calls] == [([], [])]

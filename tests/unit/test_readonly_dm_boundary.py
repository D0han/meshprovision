"""``mesh dm`` names no transport and no send API, and ``ask`` stops before it reads.

``import --record`` writes the database, so unlike ``mesh remote`` the module may name the
database's write API; what it must not name is any way to a radio or the network.
This is about the module's own names and imports: the health store it reads loads the
meshtastic library in turn, as for every ``mesh`` command.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Final

import pytest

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
    "time",
    "typing",
    "click",
    "meshprovision.cli.common",
    "meshprovision.cli.db_discard",
    "meshprovision.cli.help_format",
    "meshprovision.cli.remote_facts",
    "meshprovision.cli.streams",
    "meshprovision.db.fleets",
    "meshprovision.dm.airtime",
    "meshprovision.dm.anonymise",
    "meshprovision.dm.parse",
    "meshprovision.dm.store",
    "meshprovision.errors",
    "meshprovision.health.store",
    "meshprovision.nodeid",
    "meshprovision.remote.dm_plan",
    "meshprovision.remote.dm_render",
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


def test_the_journal_module_names_no_way_to_write_it() -> None:
    """This version only reads the airtime journal."""
    names = _identifiers(_tree(_PACKAGE / "dm" / "airtime.py"))

    assert names & {"write_json", "create_json", "open", "write_text", "mkdir", "unlink"} == set()


def _ask() -> ast.FunctionDef:
    return next(
        node
        for node in ast.walk(_tree(CLI_DM))
        if isinstance(node, ast.FunctionDef) and node.name == "dm_ask"
    )


def test_ask_refuses_before_anything_is_read() -> None:
    transmit, dry_run = _ask().body[1:3]  # body[0] is the docstring

    for guard in (transmit, dry_run):
        assert isinstance(guard, ast.If)
        assert len(guard.body) == 1
        assert isinstance(guard.body[0], ast.Raise)
    assert isinstance(transmit, ast.If)
    assert ast.unparse(transmit.test) == "transmit"
    assert isinstance(dry_run, ast.If)
    assert ast.unparse(dry_run.test) == "not dry_run"


def test_ask_opens_the_database_read_only() -> None:
    calls = [
        node
        for node in ast.walk(_ask())
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "open_database"
    ]
    assert [(call.args, call.keywords) for call in calls] == [([], [])]

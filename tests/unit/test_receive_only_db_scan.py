"""``mesh db scan`` names nothing that sends or writes to a device."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

import click
import pytest

from meshprovision.cli.db_scan import db_scan
from meshprovision.cli.main import cli
from tests.library_sends import mesh_senders
from tests.unit.test_receive_only_dm_listen import _NEVER
from tests.unit.test_remote_write_free import _identifiers, _imported, _matches, _tree

pytestmark = pytest.mark.unit

_PACKAGE: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "meshprovision"
_CLI: Final[Path] = _PACKAGE / "cli" / "db_scan.py"
_READER: Final[Path] = _PACKAGE / "provisioning" / "heard_nodes.py"
_PURE: Final[Path] = _PACKAGE / "learn" / "heard.py"
_LEARNING: Final[Path] = _PACKAGE / "cli" / "learning.py"
_HELPERS: Final[frozenset[str]] = frozenset(
    {"read_bootloader_version", "read_build_env", "decode_public_key"}
)
"""What the reader borrows from the modules that also write to devices."""

_ALLOWED_IMPORTS: Final[tuple[str, ...]] = (
    "__future__",
    "collections",
    "dataclasses",
    "datetime",
    "time",
    "typing",
    "click",
    "rich",
    "meshprovision.cli.common",
    "meshprovision.cli.help_format",
    "meshprovision.cli.learning",  # names no sender either, see below
    "meshprovision.cli.next_steps",
    "meshprovision.cli.recording",
    "meshprovision.cli.signals",
    "meshprovision.cli.transport",
    "meshprovision.db.nodes",
    "meshprovision.dm.estimate",  # pure: words for a time span
    "meshprovision.hints",
    "meshprovision.learn",
    "meshprovision.nodeid",
    "meshprovision.provisioning.connection",
    "meshprovision.provisioning.heard_nodes",
    "meshprovision.status.timefmt",
    "meshprovision.termsafe",
)


@pytest.mark.parametrize("path", [_CLI, _READER, _PURE, _LEARNING], ids=lambda path: path.stem)
def test_no_name_in_the_module_sends(path: Path) -> None:
    names = _identifiers(_tree(path))

    assert names & (mesh_senders() | _NEVER) == set()
    assert [name for name in names if re.match(r"_?(send|write|request|set[A-Z])", name)] == []


def test_the_command_imports_only_what_reads() -> None:
    offending = [
        name
        for name in _imported(_tree(_CLI))
        if not any(_matches(name, allowed) for allowed in _ALLOWED_IMPORTS)
    ]
    assert offending == []


def test_the_reader_borrows_only_what_reads() -> None:
    borrowed = {
        alias.name
        for node in ast.walk(_tree(_READER))
        if isinstance(node, ast.ImportFrom)
        and (node.module or "").startswith("meshprovision.provisioning")
        for alias in node.names
    }
    assert borrowed == _HELPERS


def test_of_the_interface_only_what_the_handshake_brought_is_read() -> None:
    read = {
        node.attr
        for path in (_CLI, _READER)
        for node in ast.walk(_tree(path))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "iface"
    }
    assert read == {"myInfo", "metadata", "nodesByNum"}


def test_it_is_a_command_of_the_group() -> None:
    group = cli.commands["db"]
    assert isinstance(group, click.Group)
    assert group.commands["scan"] is db_scan

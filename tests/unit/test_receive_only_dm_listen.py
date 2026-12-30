"""``mesh dm listen`` names nothing that sends: neither the library's methods nor our writers."""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

import click
import pytest

from meshprovision.cli.dm_listen import dm_listen
from meshprovision.cli.main import cli
from tests.library_sends import mesh_senders
from tests.unit.test_remote_write_free import _identifiers, _imported, _matches, _tree

pytestmark = pytest.mark.unit

_PACKAGE: Final[Path] = Path(__file__).resolve().parents[2] / "src" / "meshprovision"
_CLI: Final[Path] = _PACKAGE / "cli" / "dm_listen.py"
_PURE: Final[Path] = _PACKAGE / "dm" / "listen.py"
_CAPTURE: Final[Path] = _PACKAGE / "provisioning" / "fromradio_capture.py"

_NEVER: Final[frozenset[str]] = frozenset(
    {
        "localNode",
        "getNode",
        "ToRadio",
        "sendHeartbeat",
        "_sendToRadio",
        "_sendToRadioImpl",
        "_writeBytes",
        "device_session",
        "ReconnectingSession",
        "InPlaceSession",
        "apply_plan",
        "getattr",
        "__import__",
        "eval",
        "exec",
    }
)

_ALLOWED_IMPORTS: Final[tuple[str, ...]] = (
    "__future__",
    "collections",
    "datetime",
    "logging",
    "queue",
    "re",
    "time",
    "pathlib",
    "typing",
    "click",
    "meshtastic.mesh_interface",
    "meshtastic.protobuf",
    "meshprovision.cli.common",
    "meshprovision.cli.dm_next",  # names no sender either, see below
    "meshprovision.cli.dm_record",  # the same; writes the database, not the radio
    "meshprovision.cli.dm_seed_log",  # the same
    "meshprovision.cli.help_format",
    "meshprovision.cli.known_nodes",  # reads the rows only; guarded elsewhere
    "meshprovision.cli.signals",
    "meshprovision.cli.transport",
    "meshprovision.dm.listen",
    "meshprovision.dm.parse",
    "meshprovision.dm.seed_lines",  # pure: the standard library only
    "meshprovision.dm.store",
    "meshprovision.errors",
    "meshprovision.nodeid",
    "meshprovision.provisioning.connection",
    "meshprovision.provisioning.fromradio_capture",
)


@pytest.mark.parametrize("path", [_CLI, _PURE], ids=["cli", "pure"])
def test_no_name_in_the_module_sends(path: Path) -> None:
    names = _identifiers(_tree(path))

    assert names & (mesh_senders() | _NEVER) == set()
    assert [
        name for name in names if re.match(r"_?(send(?!er$)|write|request|set[A-Z])", name)
    ] == []


def test_the_packet_capture_names_no_sender() -> None:
    assert _identifiers(_tree(_CAPTURE)) & (mesh_senders() | {"_sendToRadio", "ToRadio"}) == set()


@pytest.mark.parametrize("name", ["dm_seed_log.py", "dm_record.py", "dm_next.py", "next_steps.py"])
def test_what_it_calls_when_a_reply_is_stored_names_no_sender(name: str) -> None:
    path = _PACKAGE / "cli" / name

    assert _identifiers(_tree(path)) & (mesh_senders() | {"_sendToRadio", "ToRadio"}) == set()


def test_the_command_imports_only_what_receives() -> None:
    offending = [
        name
        for name in _imported(_tree(_CLI))
        if not any(_matches(name, allowed) for allowed in _ALLOWED_IMPORTS)
    ]
    assert offending == []


def test_of_the_interface_only_two_facts_are_read() -> None:
    read = {
        node.attr
        for node in ast.walk(_tree(_CLI))
        if isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "iface"
    }
    assert read == {"myInfo", "isConnected"}


def test_it_is_a_command_of_the_group() -> None:
    group = cli.commands["dm"]
    assert isinstance(group, click.Group)
    assert group.commands["listen"] is dm_listen

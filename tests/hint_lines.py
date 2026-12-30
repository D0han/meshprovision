"""Reads the ``Next:`` block and checks its command lines against the real click tree."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Final

import click

from meshprovision.cli.common import CliContext, build_settings
from meshprovision.cli.main import cli
from meshprovision.cli.node_words import takes_known_node
from meshprovision.nodeid import NodeId

_SLOTS: Final[dict[str, str]] = {
    "<NODE>": "deadbe01",
    "<TARGET>": "deadbe02",
    "<GATEWAY>": "deadbe0a",
    "<FLEET>": "hilltops",
    "<FILE>": "answer.txt",
    "<PACKAGE.zip>": "package.zip",
    "<BACKUP>": __file__,  # click wants a file that exists
    "<BASE64>": "A" * 43 + "=",
}


def next_block(stderr: str) -> str:
    """Return the ``Next:`` block, which ends the output, or ``""``."""
    _, found, block = stderr.partition("Next:\n")
    return found + block


def next_commands(stderr: str) -> list[str]:
    """Return the command lines of the ``Next:`` block."""
    lines = next_block(stderr).splitlines()
    return [line.strip() for line in lines if line.startswith("      mesh ")]


def require_runnable(line: str, database: Path | None = None) -> click.Context:
    """Parse a command line as click would, slots filled in, without running it.

    Args:
        line: The command line.
        database: The database in which the names of nodes are looked up; a name is no node
            without one. A ``--db-path`` in the line counts more.

    Returns:
        The context of the command, with the values as it would get them.

    Raises:
        click.UsageError: If it names no command, or an option or value it does not take.
    """
    for slot, value in _SLOTS.items():
        line = line.replace(slot, value)
    assert "<" not in line, line
    program, *words = shlex.split(line, comments=True)
    assert program == "mesh", line
    context = cli.make_context("mesh", words)
    database = context.params["db_path"] or database
    if database is not None:
        context.obj = CliContext.build(
            settings=build_settings(db_path=database), non_interactive=True, force_refresh=False
        )
    while isinstance(group := context.command, click.Group):
        name, command, rest = group.resolve_command(
            context, [*context._protected_args, *context.args]
        )
        assert command is not None, line
        context = command.make_context(name, rest, parent=context)
    return context


def nodes_meant(line: str, database: Path) -> dict[str, tuple[str, ...]]:
    """Return the nodes a command line gives to the command, by parameter, as hex digits.

    Args:
        line: The command line.
        database: The database in which the names are looked up.
    """
    context = require_runnable(line, database)
    found: dict[str, tuple[str, ...]] = {}
    for param in filter(takes_known_node, context.command.params):
        value = context.params[param.name or ""]
        nodes = (value,) if isinstance(value, NodeId) else value or ()
        found[param.name or ""] = tuple(node.hex for node in nodes)
    return found

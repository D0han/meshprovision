"""Reads the ``Next:`` block and checks its command lines against the real click tree."""

from __future__ import annotations

import shlex
from typing import Final

import click

from meshprovision.cli.main import cli

_SLOTS: Final[dict[str, str]] = {
    "<NODE>": "deadbe01",
    "<TARGET>": "deadbe02",
    "<GATEWAY>": "deadbe0a",
    "<FLEET>": "hilltops",
    "<FILE>": "answer.txt",
    "<PACKAGE.zip>": "package.zip",
}


def next_block(stderr: str) -> str:
    """Return the ``Next:`` block, which ends the output, or ``""``."""
    _, found, block = stderr.partition("Next:\n")
    return found + block


def next_commands(stderr: str) -> list[str]:
    """Return the command lines of the ``Next:`` block."""
    lines = next_block(stderr).splitlines()
    return [line.strip() for line in lines if line.startswith("      mesh ")]


def require_runnable(line: str) -> None:
    """Parse a command line as click would, slots filled in, without running it.

    Raises:
        click.UsageError: If it names no command, or an option or value it does not take.
    """
    program, *words = (_SLOTS.get(word, word) for word in shlex.split(line))
    assert program == "mesh", line
    assert not [word for word in words if word.startswith("<")], line
    context = cli.make_context("mesh", words)
    while isinstance(group := context.command, click.Group):
        name, command, rest = group.resolve_command(
            context, [*context._protected_args, *context.args]
        )
        assert command is not None, line
        context = command.make_context(name, rest, parent=context)

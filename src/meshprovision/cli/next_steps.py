"""Prints the hints of :mod:`meshprovision.hints`, with what the user typed.

A hint is one or two lines of the block ``Next:`` on STDERR, after everything else a command
prints. :func:`print_next` prints none with ``--json``, ``--no-hints`` or
``MESHPROVISION_NO_HINTS=1``. The other functions read the running click command, so that a
hint repeats the node, the gateway and the options the way they were given. A node that was
not typed gets its short name (:mod:`meshprovision.cli.node_words`). Outside of a
command (a test that calls a function directly) they fall back to plain values.

Names no transport, no database layer and no command module.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import click
from click.core import ParameterSource

from meshprovision.cli.command_text import mesh_command
from meshprovision.cli.help_format import command_words, typed_arguments
from meshprovision.cli.node_words import named_hint
from meshprovision.errors import NodeIdError
from meshprovision.hints import mesh_line
from meshprovision.nodeid import NodeId

if TYPE_CHECKING:
    from collections.abc import Sequence

    from meshprovision.cli.common import CliContext
    from meshprovision.hints import Hint

__all__ = ["command_again", "is_verbose", "print_next", "reach_options", "typed_node"]

_DRY_RUN: Final[str] = "--dry-run"

_REACH: Final[tuple[str, ...]] = (
    "interface",
    "port",
    "ble_address",
    "ble_scan",
    "host",
    "timeout",
    "ble_scan_timeout",
)
"""The parameters that say how to reach a device."""


def print_next(ctx: CliContext, hints: Sequence[Hint], *, json_output: bool = False) -> None:
    """Print what to do next, on STDERR.

    Args:
        ctx: The shared CLI context.
        hints: The hints; none prints nothing.
        json_output: Whether the command prints a JSON document: then nothing is printed.
    """
    if json_output or ctx.settings.no_hints or not hints:
        return
    ctx.info("Next:")
    for hint in hints:
        ctx.info(f"  - {hint.text}")
        if hint.command:
            command = named_hint(ctx, hint.command)
            ctx.info(f"      {mesh_command(command.removeprefix('mesh '))}")


def command_again(*added: str, before: Sequence[str] = ()) -> str:
    """Return the running command line as typed, without ``--dry-run``.

    Args:
        *added: Options to add.
        before: Global options to put before the subcommand.

    Returns:
        The line without the global options given, which :func:`print_next` adds.
    """
    current = click.get_current_context(silent=True)
    if current is None:
        return mesh_line(*before, *added)
    names = command_words(current)
    typed = typed_arguments(current)
    # What follows a "--" is no option, whatever it looks like.
    end = typed.index("--") if "--" in typed else len(typed)
    options = (word for word in typed[:end] if word != _DRY_RUN)
    return mesh_line(*before, *names, *options, *added, *typed[end:])


def is_verbose() -> bool:
    """Whether ``-v`` was given on this command line."""
    current = click.get_current_context(silent=True)
    return current is not None and bool(current.find_root().params.get("verbose"))


def typed_node(node: NodeId) -> str:
    """Return a node's id the way it was typed on this command line, else its hex digits.

    Args:
        node: The node.
    """
    current = click.get_current_context(silent=True)
    for word in () if current is None else typed_arguments(current):
        for candidate in (word, word.partition("=")[2]):
            try:
                if NodeId.parse(candidate) == node:
                    return candidate
            except NodeIdError:
                continue
    return node.hex


def reach_options() -> tuple[str, ...]:
    """Return the transport options given on this command line, as words."""
    current = click.get_current_context(silent=True)
    if current is None:
        return ()
    words: list[str] = []
    for param in current.command.params:
        given = current.get_parameter_source(param.name or "") is ParameterSource.COMMANDLINE
        if param.name in _REACH and given and isinstance(param, click.Option):
            words.append(param.opts[0])
            if not param.is_flag:
                words.append(str(current.params[param.name]))
    return tuple(words)

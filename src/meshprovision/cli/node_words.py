"""Puts the short names of nodes into a suggested command, where the command takes them.

The hints and the items of ``mesh next`` are worded with ids. What stands for a node is told by
the program itself: the words that go to a parameter whose callback resolves names. So a file, a
fleet or the id of a node to add stays as it is, whatever it looks like. So does every node of a
command that takes ids only. Names no transport.
"""

from __future__ import annotations

import re
import shlex
from typing import TYPE_CHECKING, Final

import click

from meshprovision.cli.common import node_id_callback, node_ids_callback
from meshprovision.cli.help_format import typed_arguments
from meshprovision.cli.node_names import ID_ONLY_COMMANDS, name_for, node_rows, resolved_names
from meshprovision.errors import NodeIdError
from meshprovision.nodeid import NodeId

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator

    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord

__all__ = ["named_hint", "named_line", "takes_known_node"]

_WORD_RE: Final[re.Pattern[str]] = re.compile(r"""(?:'[^']*'|"[^"]*"|\\.|[^\s'"\\])+""")
"""One word of a command line, with its quotes."""


def takes_known_node(param: click.Parameter) -> bool:
    """Whether a parameter is a node of the database, given by its id or its short name.

    Args:
        param: An option or argument of a ``mesh`` command.
    """
    return param.callback in (node_id_callback, node_ids_callback)


def named_line(line: str, rows: Iterable[NodeRecord]) -> str:
    """Return a command line with the short name of each node that has a safe one.

    Args:
        line: The line, ``mesh`` first and without the options that choose a file.
        rows: The database's rows, archived ones too.
    """
    every = tuple(rows)
    return _reworded(line, lambda node: name_for(node, every), kept=frozenset())


def named_hint(ctx: CliContext, line: str) -> str:
    """Return the command line of a hint with the short names of the nodes.

    A node that was typed as an id stays the way it was typed. One that was typed by its name
    gets the name it has by now.

    Args:
        ctx: The CLI context.
        line: The line, as for :func:`named_line`.
    """
    current = click.get_current_context(silent=True)
    typed = () if current is None else typed_arguments(current)
    kept = frozenset(part for word in typed for part in (word, word.partition("=")[2]))
    # Read only when there is a node to name.
    return _reworded(line, lambda node: name_for(node, node_rows(ctx)), kept=kept)


def _reworded(line: str, name_of: Callable[[NodeId], str], *, kept: frozenset[str]) -> str:
    current = click.get_current_context(silent=True)
    if current is None:
        return line
    names = resolved_names()
    parts, end = [], 0
    for start, stop, option, word in _node_words(current.find_root(), line):
        node = names.get(word)
        if node is None:
            try:
                node = NodeId.parse(word)
            except NodeIdError:
                continue  # a word for the reader to fill in
            if word in kept:
                continue
        parts += [line[end:start], option, name_of(node)]
        end = stop
    return "".join((*parts, line[end:]))


def _node_words(root: click.Context, line: str) -> Iterator[tuple[int, int, str, str]]:
    """Yield where each node of a line is, the ``--option=`` before it, and the word itself."""
    command: click.Command = root.command
    path: tuple[str, ...] = ()
    arguments = _arguments(command)
    value_of: click.Parameter | None = None
    is_literal = False
    for match in list(_WORD_RE.finditer(line))[1:]:
        word = "".join(shlex.split(match[0]))
        before = ""
        if value_of is not None:
            param, value_of = value_of, None
        elif word == "--" and not is_literal:
            is_literal = True
            continue
        elif word.startswith("-") and word != "-" and not is_literal:
            name, equals, value = word.partition("=")
            option = _option(command, name)
            if option is None or not equals:
                value_of = option
                continue
            param, before, word = option, name + equals, value
        elif isinstance(command, click.Group):
            found = command.get_command(root, word)
            if found is None:
                return
            command, arguments, path = found, _arguments(found), (*path, word)
            if path in ID_ONLY_COMMANDS:
                return
            continue
        elif arguments:
            param = arguments[0] if arguments[0].nargs == -1 else arguments.pop(0)
        else:
            return
        if takes_known_node(param):
            yield match.start(), match.end(), before, word


def _arguments(command: click.Command) -> list[click.Parameter]:
    return [param for param in command.params if isinstance(param, click.Argument)]


def _option(command: click.Command, name: str) -> click.Option | None:
    """Return the option of that name if it takes a value."""
    return next(
        (
            param
            for param in command.params
            if isinstance(param, click.Option)
            and name in param.opts
            and not (param.is_flag or param.count)
        ),
        None,
    )

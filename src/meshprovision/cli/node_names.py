"""Turns the short name of a node in the database into its id, and an id into that name.

The one place where a name stands for a node. A command that takes a node of the database gets
it from :func:`resolve_name`, which matches a whole name and refuses one that more than one row
has, archived rows included: nothing here ever picks a node. What reads as an id is an id and
does not get here. A suggested command gets :func:`name_for`, a name that needs no quotes and
leads back to the same row, else the id. The commands of :data:`ID_ONLY_COMMANDS` take no name
and are suggested with ids.

The rows are read once per run, and again only when the file changed since: a command that
renames a node suggests the new name. Nothing is written, not even the safety copy. Imports the
database layer inside the function, as :mod:`meshprovision.cli.common` does.
"""

from __future__ import annotations

import re
import unicodedata
from typing import TYPE_CHECKING, Any, Final

import click

from meshprovision.errors import MeshprovisionError, NodeIdError
from meshprovision.nodeid import NodeId
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord

__all__ = [
    "ID_ONLY_COMMANDS",
    "UnusableNameError",
    "command_words",
    "find_named",
    "name_for",
    "node_rows",
    "resolve_name",
    "resolved_names",
]

ID_ONLY_COMMANDS: Final[frozenset[tuple[str, ...]]] = frozenset(
    {("dm", "seed"), ("dm", "seed-stop"), ("dm", "install")}
)
"""The commands that steer a firmware transfer or an install on a node over the radio.

A wrong node could be left without working firmware, so every node of theirs, the gateway
included, is named by its id."""

_ROWS_KEY: Final[str] = "meshprovision.cli.node_rows"
"""``click.Context.meta`` key of the rows read in this run, with the state of the file."""

_RESOLVED_KEY: Final[str] = "meshprovision.cli.resolved_names"
"""``click.Context.meta`` key of the names typed in this run, each with its node."""

_PLAIN_NAME_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._-]{0,23}")
"""A name that is one word in every shell and cannot be taken for an option."""

_MAX_SHOWN: Final[int] = 40
"""How much of a name a message repeats."""


class UnusableNameError(Exception):
    """A name that nodes of the database have, but that does not say which one is meant."""


def command_words(ctx: click.Context) -> tuple[str, ...]:
    """Return the words of the running subcommand, such as ``("dm", "ask")``.

    Args:
        ctx: The context of that subcommand.
    """
    return tuple(ctx.command_path.split(" ")[1:])


def node_rows(ctx: CliContext) -> tuple[NodeRecord, ...]:
    """Return the database's rows, or none when it cannot be read.

    Args:
        ctx: The CLI context.
    """
    current = click.get_current_context(silent=True)
    meta: dict[str, Any] = {} if current is None else current.meta
    path = ctx.settings.db_path
    try:
        found = path.stat()
    except OSError:
        return ()
    state = (path, found.st_ino, found.st_mtime_ns, found.st_size)
    held = meta.get(_ROWS_KEY)
    if held is None or held[0] != state:
        held = meta[_ROWS_KEY] = (state, _read_rows(ctx))
    rows: tuple[NodeRecord, ...] = held[1]
    return rows


def _read_rows(ctx: CliContext) -> tuple[NodeRecord, ...]:
    from meshprovision.db.nodes import NodeRepository
    from meshprovision.db.ods import OdsDatabase

    try:
        db = OdsDatabase(ctx.settings.db_path)
        db.load(refresh_copy=False)
        return tuple(NodeRepository(db).all())
    except (MeshprovisionError, OSError):
        return ()


def _folded(name: str) -> str:
    """Return the form in which two names are compared: composed, without upper and lower case."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", name).casefold())


def _is_id(text: str) -> bool:
    try:
        NodeId.parse(text)
    except NodeIdError:
        return False
    return True


def _with_name(name: str, rows: Iterable[NodeRecord]) -> tuple[NodeRecord, ...]:
    wanted = _folded(name)
    return tuple(row for row in rows if wanted and _folded(row.short_name) == wanted)


def find_named(name: str, rows: Iterable[NodeRecord]) -> NodeId | None:
    """Return the node whose short name is ``name``, or ``None`` when no row has it.

    Args:
        name: The whole name; upper and lower case are the same.
        rows: The database's rows, archived ones too.

    Raises:
        UnusableNameError: If more than one row has the name, or only an archived one.
    """
    found = _with_name(name, rows)
    if not found:
        return None
    said = repr(name if len(name) <= _MAX_SHOWN else f"{name[:_MAX_SHOWN]}...")
    if len(found) > 1:
        ids = ", ".join(
            f"{row.node.display}{' (archived)' if row.is_archived else ''}" for row in found
        )
        raise UnusableNameError(f"The name {said} is used by {len(found)} nodes: {ids}; use the id")
    if found[0].is_archived:
        raise UnusableNameError(
            f"The name {said} is that of {found[0].node.display}, which is archived; use the id"
        )
    return found[0].node


def resolve_name(typed: str, ctx: CliContext | None) -> NodeId | None:
    """Return the node of the database that ``typed`` names, and say on STDERR which one it is.

    Args:
        typed: What was typed where a node belongs, and is not an id.
        ctx: The CLI context, or ``None`` when there is none yet.

    Returns:
        ``None`` when no row has that short name or the database cannot be read.

    Raises:
        UnusableNameError: If the name does not say which node is meant.
    """
    node = None if ctx is None else find_named(typed, node_rows(ctx))
    if ctx is None or node is None:
        return None
    current = click.get_current_context(silent=True)
    names = {} if current is None else current.meta.setdefault(_RESOLVED_KEY, {})
    if node not in names.values():
        ctx.info(f"Node name '{terminal_safe(typed[:_MAX_SHOWN])}' is {node.display}.")
    names[typed] = node
    return node


def resolved_names() -> Mapping[str, NodeId]:
    """Return the names typed on this command line, each with the node it was resolved to."""
    current = click.get_current_context(silent=True)
    names: Mapping[str, NodeId] = {} if current is None else current.meta.get(_RESOLVED_KEY, {})
    return names


def name_for(node: NodeId, rows: Iterable[NodeRecord]) -> str:
    """Return the word for a node in a suggested command: its short name, or its hex digits.

    The name only when it is one plain word, does not read as an id, and no other row has it.

    Args:
        node: The node.
        rows: The database's rows, archived ones too.
    """
    every = tuple(rows)
    name = next((row.short_name for row in every if row.node_id == node.hex), "")
    if _PLAIN_NAME_RE.fullmatch(name) is None or _is_id(name):
        return node.hex
    try:
        found = find_named(name, every)
    except UnusableNameError:
        return node.hex
    return name if found == node else node.hex

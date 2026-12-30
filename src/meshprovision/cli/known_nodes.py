"""Looks a mistyped node up in the database, to say which one may have been meant.

Only for an error message: whatever keeps the database from being read here is
left for the command itself to report, on a run that gets that far. The rows
come from :mod:`meshprovision.cli.node_names`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from meshprovision.cli.command_text import with_invocation_globals
from meshprovision.cli.node_names import node_rows
from meshprovision.node_match import (
    LIST_HINT,
    close_nodes,
    close_to_id,
    did_you_mean,
    missing_node_hint,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.nodeid import NodeId

__all__ = [
    "ADD_A_NODE",
    "ID_FORM_HINT",
    "ID_ONLY_HINT",
    "NEW_ID_FORM_HINT",
    "known_node_hint",
    "print_if_unknown",
    "print_missing_nodes",
]

ADD_A_NODE: Final[str] = (
    "Add one with `mesh provision` or `mesh adopt` (a device you can connect to), or with "
    "`mesh fleet add` (any other node)."
)
"""What an empty list of nodes leads to."""

ID_FORM_HINT: Final[str] = (
    "A node is named by its id, 8 hex digits such as deadbe01 or '!deadbe01', or by the short name "
    "it has in the database."
)
"""How to name a node that is in the database."""

ID_ONLY_HINT: Final[str] = (
    "For this command a node is named by its id, 8 hex digits such as deadbe01 or '!deadbe01', "
    "not by its name."
)
"""How to name a node to a command of :data:`~meshprovision.cli.node_names.ID_ONLY_COMMANDS`."""

NEW_ID_FORM_HINT: Final[str] = (
    "This takes an id, 8 hex digits such as deadbe01 or '!deadbe01', and no name."
)
"""How to name a node that may not be in the database yet."""


def known_node_hint(typed: str, ctx: CliContext | None) -> str:
    """Return which node ``typed`` may mean and where the ids are, with a leading space.

    Args:
        typed: What was typed where a node id belongs.
        ctx: The CLI context, or ``None`` when there is none yet.

    Returns:
        ``""`` when there is no database with nodes to look in.
    """
    rows = () if ctx is None else node_rows(ctx)
    if not rows:
        return ""
    guess = did_you_mean(close_nodes(typed, rows))
    return "".join(f" {part}" for part in (guess, with_invocation_globals(LIST_HINT)) if part)


def print_missing_nodes(
    ctx: CliContext, nodes: Iterable[NodeId], records: Iterable[NodeRecord]
) -> None:
    """Say on STDERR which nodes the ids without a row may mean.

    An archived node has one: the report names the archive, and no other node was meant.

    Args:
        ctx: The CLI context.
        nodes: The ids the operator gave.
        records: The database's rows.
    """
    rows = tuple(records)
    known = {record.node_id for record in rows}
    for node in dict.fromkeys(nodes):
        if node.hex not in known:
            hint = missing_node_hint(node, rows)
            ctx.info(f"Hint: {node.display} is not in the database. {hint}")


def print_if_unknown(ctx: CliContext, *nodes: NodeId, only_close: bool = False) -> None:
    """Say on STDERR which node an id without a row may mean, for a command that needs no row.

    A short name such as ``be01`` reads as an id, so it may not be the node that was meant.
    Says nothing when there is no database with nodes to look in.

    Args:
        ctx: The CLI context.
        *nodes: The ids the operator gave.
        only_close: Whether to say nothing of an id that no node comes close to, for a
            command that is meant for any node.
    """
    rows = node_rows(ctx) if nodes else ()
    if rows:
        said = (node for node in nodes if not only_close or close_to_id(node, rows))
        print_missing_nodes(ctx, said, rows)

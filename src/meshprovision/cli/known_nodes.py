"""Looks a mistyped node up in the database, to say which one may have been meant.

Only for an error message: whatever keeps the database from being read here is
left for the command itself to report, on a run that gets that far. Imports
the database layer inside the function, as :mod:`meshprovision.cli.common` does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from meshprovision.cli.command_text import with_invocation_globals
from meshprovision.errors import MeshprovisionError
from meshprovision.node_match import LIST_HINT, close_nodes, did_you_mean, missing_node_hint

if TYPE_CHECKING:
    from collections.abc import Iterable

    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.nodeid import NodeId

__all__ = ["ADD_A_NODE", "ID_FORM_HINT", "known_node_hint", "print_missing_nodes"]

ADD_A_NODE: Final[str] = (
    "Add one with `mesh provision` or `mesh adopt` (a device you can connect to), or with "
    "`mesh fleet add` (any other node)."
)
"""What an empty list of nodes leads to."""

ID_FORM_HINT: Final[str] = (
    "A node is named by its id, 8 hex digits such as deadbe01 or '!deadbe01', not by its name."
)


def _rows(ctx: CliContext) -> tuple[NodeRecord, ...]:
    """Return the database's rows, or none when it cannot be read."""
    from meshprovision.db.nodes import NodeRepository
    from meshprovision.db.ods import OdsDatabase

    try:
        db = OdsDatabase(ctx.settings.db_path)
        db.load()
        return tuple(NodeRepository(db).all())
    except (MeshprovisionError, OSError):
        return ()


def known_node_hint(typed: str, ctx: CliContext | None) -> str:
    """Return which node ``typed`` may mean and where the ids are, with a leading space.

    Args:
        typed: What was typed where a node id belongs.
        ctx: The CLI context, or ``None`` when there is none yet.

    Returns:
        ``""`` when there is no database with nodes to look in.
    """
    rows = () if ctx is None else _rows(ctx)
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

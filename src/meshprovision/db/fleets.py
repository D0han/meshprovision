"""Group the ``Nodes`` sheet's rows into fleets, and change which one a node is in.

The database half of ``mesh fleet``: counting the rows of each fleet,
adding a row for a node nobody here ever connected to (a friend's, or one
that matters to the network), and setting the ``fleet`` and ``watch``
cells. Like :mod:`meshprovision.db.renumber`, everything here changes the
session in memory only; the caller saves.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import ManagementMode
from meshprovision.errors import (
    ARCHIVED_NODE_HINT,
    DuplicateNodeError,
    NodeArchivedError,
    NodeNotFoundError,
)
from meshprovision.fleet import Watch
from meshprovision.node_match import missing_node_hint

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

    from meshprovision.db.nodes import NodeRepository
    from meshprovision.nodeid import NodeId

__all__ = [
    "FleetSummary",
    "NodeChange",
    "add_observed_node",
    "apply_changes",
    "plan_changes",
    "refuse_existing_node",
    "require_active_node",
    "summarize_fleets",
]

_NOT_FOUND_HINT: Final[str] = (
    "`mesh db list` shows the ids the database has; `mesh fleet add` adds a node you "
    "cannot connect to."
)


@dataclass(frozen=True, slots=True)
class FleetSummary:
    """How many rows one fleet has.

    Attributes:
        fleet: The ``fleet`` cells' value, ``""`` for the rows without one.
        active: Its rows that are not archived.
        archived: Its archived rows.
        watch_set: How many active rows carry each ``watch`` value
            themselves; a row with none, or an unrecognized one, is in no
            count.
    """

    fleet: str
    active: int
    archived: int
    watch_set: Mapping[Watch, int]


@dataclass(frozen=True, slots=True)
class NodeChange:
    """One node's row before and after ``mesh fleet set``.

    Attributes:
        before: The row as it is.
        after: The row as it is to be, equal to ``before`` when it already
            is that way.
    """

    before: NodeRecord
    after: NodeRecord

    @property
    def changed(self) -> bool:
        """Whether there is anything to write.

        Returns:
            ``True`` if the two rows differ.
        """
        return self.before != self.after


def summarize_fleets(
    records: Iterable[NodeRecord], *, defined: Iterable[str] = ()
) -> tuple[FleetSummary, ...]:
    """Count the rows of every fleet.

    Args:
        records: Every ``Nodes`` row.
        defined: The fleets ``fleets.yaml`` defines, counted also when no
            row names them.

    Returns:
        One summary per fleet, by name, after the one for the rows without
        a fleet, which is always there.
    """
    groups: dict[str, list[NodeRecord]] = {name: [] for name in ("", *defined)}
    for record in records:
        groups.setdefault(record.fleet, []).append(record)
    return tuple(_summarize(fleet, groups[fleet]) for fleet in sorted(groups))


def _summarize(fleet: str, records: list[NodeRecord]) -> FleetSummary:
    """Count one fleet's rows."""
    active = [record for record in records if not record.is_archived]
    levels = Counter(record.watch_level for record in active)
    return FleetSummary(
        fleet=fleet,
        active=len(active),
        archived=len(records) - len(active),
        watch_set={level: levels[level] for level in Watch},
    )


def refuse_existing_node(nodes: NodeRepository, node: NodeId, *, fleet: str) -> None:
    """Refuse to add a node that already has a row.

    Args:
        nodes: The node repository.
        node: The node to add.
        fleet: The fleet it was to be added to, for the hint.

    Raises:
        DuplicateNodeError: If ``node`` has a row, archived or not.
    """
    existing = nodes.find(node)
    if existing is None:
        return
    message = f"Node {node.display} already has a row in the database"
    if existing.is_archived:
        raise DuplicateNodeError(
            f"{message}, archived via `mesh db forget`.",
            node_id=node.display,
            hint=ARCHIVED_NODE_HINT,
        )
    raise DuplicateNodeError(
        f"{message}.",
        node_id=node.display,
        hint=f"To change its fleet: `mesh fleet set {node.hex} --fleet {fleet}`.",
    )


def add_observed_node(
    nodes: NodeRepository,
    node: NodeId,
    *,
    fleet: str,
    watch: str = "",
    short_name: str = "",
    long_name: str = "",
) -> NodeRecord:
    """Add a row for a node that was never connected, in memory only.

    The row is ``observed``, so ``mesh provision`` leaves the node alone
    until ``--enroll``. Its role and region stay empty, like everything
    else nobody read from the device.

    Args:
        nodes: The node repository.
        node: The node to add.
        fleet: The fleet it belongs to.
        watch: Its ``watch`` value, ``""`` for the fleet's default.
        short_name: Its short name, ``""`` when unknown.
        long_name: Its long name, ``""`` when unknown.

    Returns:
        The new row.

    Raises:
        DuplicateNodeError: If ``node`` has a row, archived or not.
    """
    refuse_existing_node(nodes, node, fleet=fleet)
    return nodes.upsert(
        NodeRecord(
            node_id=node.hex,
            short_name=short_name,
            long_name=long_name,
            role="",
            region="",
            management=ManagementMode.OBSERVED,
            fleet=fleet,
            watch=watch,
        )
    )


def require_active_node(nodes: NodeRepository, node: NodeId) -> NodeRecord:
    """Return a node's row, refusing one that is missing or archived.

    Args:
        nodes: The node repository.
        node: The node.

    Returns:
        Its row.

    Raises:
        NodeNotFoundError: If it has no row.
        NodeArchivedError: If it is archived.
    """
    record = nodes.find(node)
    if record is None:
        raise NodeNotFoundError(
            f"Node {node.display} not found in database",
            node_id=node.hex,
            source="database",
            hint=missing_node_hint(node, nodes.all(), _NOT_FOUND_HINT),
        )
    if record.is_archived:
        raise NodeArchivedError(
            f"Node {node.display} was archived via `mesh db forget`.", node_id=node.display
        )
    return record


def plan_changes(
    nodes: NodeRepository,
    targets: Iterable[NodeId],
    *,
    fleet: str | None = None,
    watch: str | None = None,
) -> tuple[NodeChange, ...]:
    """Work out what setting ``fleet`` and ``watch`` on some nodes changes.

    Every node is checked before anything is returned, so one wrong id
    leaves them all as they are.

    Args:
        nodes: The node repository.
        targets: The nodes; one named twice counts once.
        fleet: The new fleet, ``""`` for none, ``None`` to leave it.
        watch: The new ``watch`` value, ``""`` for none, ``None`` to leave it.

    Returns:
        One entry per node, in the order given.

    Raises:
        NodeNotFoundError: If a node has no row.
        NodeArchivedError: If a node is archived.
    """
    cells = {
        name: value for name, value in (("fleet", fleet), ("watch", watch)) if value is not None
    }
    changes = []
    for node in dict.fromkeys(targets):
        record = require_active_node(nodes, node)
        changes.append(NodeChange(before=record, after=record.with_updates(**cells)))
    return tuple(changes)


def apply_changes(nodes: NodeRepository, changes: Iterable[NodeChange]) -> None:
    """Store the rows that differ, in memory only, their timestamps unchanged.

    Args:
        nodes: The node repository.
        changes: What :func:`plan_changes` returned.
    """
    for change in changes:
        if change.changed:
            nodes.upsert(change.after, touch=False)

"""Which nodes make ``mesh status`` exit 7, by how closely each one is watched.

Pure. A node's level is its row's ``watch`` cell, else its fleet's default,
else ``normal`` (:meth:`~meshprovision.status.fleets.FleetScope.watch_of`).
A failed source is no node's, and counts whatever the levels.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from meshprovision.fleet import Watch
from meshprovision.hints import StaleNode
from meshprovision.lora_ota import LoraOta
from meshprovision.status.merge import Availability

if TYPE_CHECKING:
    from meshprovision.status.merge import MergedNode

__all__ = ["any_watched", "is_alarming", "stale_critical", "unheard_critical"]

_ALARMING: Final[Mapping[Watch, frozenset[Availability]]] = MappingProxyType(
    {
        Watch.CRITICAL: frozenset(
            {Availability.STALE, Availability.OFFLINE, Availability.UNKNOWN},
        ),
        Watch.NORMAL: frozenset({Availability.OFFLINE, Availability.UNKNOWN}),
        Watch.QUIET: frozenset(),
    }
)
"""The states that count in the exit code, by level."""


def is_alarming(node: MergedNode) -> bool:
    """Tell whether a node makes the exit code 7.

    Args:
        node: The reported node.

    Returns:
        ``True`` for a state its level counts; a node no source gives a
        last-seen time for counts only when it has a row that is not
        archived.
    """
    if node.availability is Availability.UNKNOWN and not node.in_active_database:
        return False
    return node.availability in _ALARMING[node.watch]


def stale_critical(nodes: Iterable[MergedNode]) -> int:
    """Count the nodes that are only stale, yet count in the exit code.

    Args:
        nodes: The reported nodes.

    Returns:
        How many critical ones are stale.
    """
    return sum(
        node.watch is Watch.CRITICAL and node.availability is Availability.STALE for node in nodes
    )


def unheard_critical(nodes: Iterable[MergedNode]) -> tuple[StaleNode, ...]:
    """Pick the critical nodes that count in the exit code, for the hints.

    Args:
        nodes: The reported nodes.

    Returns:
        One entry per such node, in order.
    """
    return tuple(
        StaleNode(
            node.node_id.hex,
            answers_commands=node.management == "template"
            and node.record is not None
            and node.record.lora_ota in (LoraOta.NODE, LoraOta.HUB),
        )
        for node in nodes
        if node.watch is Watch.CRITICAL and node.in_active_database and is_alarming(node)
    )


def any_watched(nodes: Iterable[MergedNode]) -> bool:
    """Tell whether a report names the levels: only when some node's is not ``normal``.

    Args:
        nodes: The reported nodes.

    Returns:
        Whether one is critical or quiet.
    """
    return any(node.watch is not Watch.NORMAL for node in nodes)

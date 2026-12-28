"""What fleets change in ``mesh status`` and ``mesh health``: which nodes, judged by what.

Pure. ``--fleet`` limits a report to some fleets' nodes, and a
template-managed node is expected as often, and on the modem preset, as its
own fleet's settings say. A node in no fleet, or in one whose settings are
not known, takes the template's. A fleet also gives the ``watch`` level of
its nodes that carry none themselves.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, TypeAlias

from meshprovision.db.fleet_select import select_fleets
from meshprovision.db.schema import ManagementMode
from meshprovision.fleet import Watch

if TYPE_CHECKING:
    from meshprovision.db.node_record import NodeRecord
    from meshprovision.nodeid import NodeId

__all__ = ["FleetScope", "TemplateHints"]

TemplateHints: TypeAlias = tuple[timedelta | None, str | None]
"""A template's node-info interval and modem preset, each ``None`` when it gives none."""


@dataclass(frozen=True, slots=True)
class FleetScope:
    """The fleets' part of a report's options.

    Attributes:
        only: Report on the nodes of these fleets only; empty for all.
        defined: The fleets ``fleets.yaml`` defines, known to ``only``
            even when no row names them.
        hints: What each fleet's own template says; a fleet left out has
            the template's.
        watch: The default ``watch`` level of each defined fleet.
    """

    only: tuple[str, ...] = ()
    defined: frozenset[str] = frozenset()
    hints: Mapping[str, TemplateHints] = field(default_factory=dict)
    watch: Mapping[str, Watch] = field(default_factory=dict)

    def reported(
        self, records: Mapping[NodeId, NodeRecord], asked: tuple[NodeId, ...]
    ) -> tuple[NodeId, ...]:
        """Pick the nodes to report on.

        Args:
            records: Every row of the database, by node.
            asked: The nodes the operator named, if any.

        Returns:
            ``asked`` when there are any, archived ones too; else every
            active node, or those of :attr:`only`, in ``records`` order.

        Raises:
            SettingsError: If a fleet of :attr:`only` is not known.
        """
        if asked:
            return asked
        rows = (
            select_fleets(records.values(), self.only, defined=self.defined)
            if self.only
            else records.values()
        )
        return tuple(row.node for row in rows if not row.is_archived)

    def hints_for(self, record: NodeRecord | None, default: TemplateHints) -> TemplateHints:
        """Say what the templates know of one node.

        Args:
            record: The node's row, or ``None`` when it has none.
            default: The template's own hints.

        Returns:
            Its fleet's hints, else ``default``; nothing for a node that is
            not template-managed.
        """
        if record is None or record.management is not ManagementMode.TEMPLATE:
            return None, None
        return self.hints.get(record.fleet, default)

    def watch_of(self, record: NodeRecord | None) -> Watch:
        """Say how closely one node is watched.

        Args:
            record: The node's row, or ``None`` when it has none.

        Returns:
            Its own ``watch`` cell's level, else its fleet's default, else
            ``normal``; a cell that holds no level counts as empty.
        """
        if record is None:
            return Watch.NORMAL
        return record.watch_level or self.watch.get(record.fleet, Watch.NORMAL)

    def accepted(self) -> FleetScope:
        """Keep the fleets of :attr:`only` known, for the later polls of ``--watch``.

        Returns:
            The scope: when the last row of a fleet leaves it, the report
            is empty instead of refused.
        """
        return dataclasses.replace(self, defined=self.defined | frozenset(self.only))

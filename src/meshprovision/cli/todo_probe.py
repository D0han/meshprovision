"""Finds the nodes that ``mesh next`` suggests to ``mesh probe``: only what that would not refuse.

A row is worth a question when it lacks a name, the hardware or a position, when nothing ever
confirmed it, or when ``mesh db scan`` saw something else later. Asking once settles all three,
so a node that has no position is not named for ever. An empty firmware version is no reason by
itself: a probe only learns it from a node whose recorded build has LoRaOTA. Reads only.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from meshprovision.cli.dm_inputs import Asking, command_inputs
from meshprovision.cli.probe_asked import left_out_finding
from meshprovision.cli.probe_options import MAX_NODES
from meshprovision.db.schema import ManagementMode
from meshprovision.dm.parse import DmCommand
from meshprovision.learn.asked import SILENCE, Asked, last_asked, read_asked, silent_until
from meshprovision.learn.decide import Trust
from meshprovision.learn.journal import open_differences
from meshprovision.nodeid import NodeId
from meshprovision.remote.probe_group import plan_group
from meshprovision.remote.probe_plan import ProbeKind, ProbePlan, plan_probe
from meshprovision.todo import Kind, Todo
from meshprovision.todo_probe import Needy, nodes_to_probe

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.config.template import LoraSection
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.learn.agreed import Agreed
    from meshprovision.learn.journal import Entry

__all__ = ["ProbeDesk"]

_BUSY: Final = frozenset({Kind.TRANSFER, Kind.INSTALL})
_KINDS: Final = (ProbeKind.NODE_INFO, ProbeKind.POSITION, ProbeKind.TELEMETRY)


@dataclass(frozen=True, slots=True)
class ProbeDesk:
    """What is stored of the nodes, as far as a probe goes by it.

    Attributes:
        cache_dir: The cache directory, once it passed the trust check.
        database: The database, by :func:`meshprovision.learn.journal.database_name`.
        lora: The template's ``lora`` section.
        active: The rows that are not archived.
        keys: The recorded public keys, by ref.
        learned: The journal of this database.
        agreed: What websites agreed with, by node and column.
        gateway: The gateway of the settings, by hex digits, ``None`` without one.
        now: The time, in Unix seconds.
    """

    cache_dir: Path
    database: str
    lora: LoraSection
    active: Sequence[NodeRecord]
    keys: Mapping[str, bytes]
    learned: Sequence[Entry]
    agreed: Mapping[tuple[str, str], Agreed]
    gateway: str | None
    now: float

    def items(self, chosen: Sequence[NodeRecord], *, others: Sequence[Todo]) -> tuple[Todo, ...]:
        """Return the item, or none when no node needs to be asked or may be asked now.

        Args:
            chosen: The active rows to look at.
            others: The other items: a node that sends or gets an image is left alone.
        """
        busy = {node for one in others if one.kind in _BUSY for node in (one.node, one.target)}
        asked = read_asked(self.cache_dir)
        reasons = {
            row.node_id: why
            for row in chosen
            if row.node_id not in busy and (why := self._why(row, asked))
        }
        for gateway in self._gateways(reasons, asked):
            rows = [row for row in chosen if row.node_id in reasons and row is not gateway]
            plans = self._that_fit(gateway, rows[:MAX_NODES], asked)
            if not plans:
                continue
            nodes = [plan.destination.removeprefix("!") for plan in plans]
            return (
                nodes_to_probe(
                    [Needy(node, reasons[node]) for node in nodes],
                    len(rows) - len(nodes),
                    gateways=self._able(gateway, nodes, reasons, asked),
                    is_set=self.gateway is not None,
                ),
            )
        return ()

    def _why(self, row: NodeRecord, asked: Sequence[Asked]) -> str:
        """Say what a probe may put right in a row, ``""`` for nothing."""
        found = [entry for entry in asked if entry.node == row.node_id]
        last = max(found, key=lambda entry: entry.at, default=None)
        at = datetime.fromtimestamp(self.now, tz=UTC)
        if silent_until(last, at) is not None:
            return ""
        if self._differs_since(row, last):
            return "a device heard something else of it than the database has"
        if last is not None and (at - last.at < SILENCE or self._is_settled(last)):
            return ""
        lacks = [
            name
            for name, is_empty in (
                ("name", not (row.long_name and row.short_name)),
                ("hardware", not row.hw_model),
                ("position", row.gps_lat is None or row.gps_lon is None),
            )
            if is_empty
        ]
        if lacks:
            return f"no {', '.join(lacks)}"
        return "" if self._is_confirmed(row) else "nothing ever confirmed its row"

    def _is_settled(self, last: Asked) -> bool:
        return last.is_answered and last.recorded_in == self.database

    def _differs_since(self, row: NodeRecord, last: Asked | None) -> bool:
        cells = row.to_row()  # without the key: another one is for `mesh peers`, not a probe
        return any(
            entry.node == row.node_id
            and entry.trust is Trust.HEARD
            and (last is None or entry.at > last.at)
            and cells.get(entry.column) == entry.before
            for entry in open_differences(self.learned).values()
        )

    def _is_confirmed(self, row: NodeRecord) -> bool:
        return (
            row.last_updated_ts is not None
            or any(entry.node == row.node_id for entry in self.learned)
            or any(node == row.node_id for node, _ in self.agreed)
        )

    def _gateways(self, reasons: Collection[str], asked: Sequence[Asked]) -> list[NodeRecord]:
        """Return the gateways to try: the one set, the one used last, or your own nodes.

        A node that is only observed is somebody else's, and not yours to connect.
        """
        if self.gateway is not None:
            return [row for row in self.active if row.node_id == self.gateway]
        used = max(asked, key=lambda entry: entry.at, default=None)
        if used is not None and (last := [r for r in self.active if r.node_id == used.gateway]):
            return last
        own = [row for row in self.active if row.management is ManagementMode.TEMPLATE]
        return sorted(own, key=lambda row: row.node_id in reasons)

    def _able(
        self,
        first: NodeRecord,
        nodes: Sequence[str],
        reasons: Collection[str],
        asked: Sequence[Asked],
    ) -> tuple[str, ...]:
        """Return the gateways to name: the one set or used last, else each of your own nodes."""
        is_known = self.gateway is not None or any(one.gateway == first.node_id for one in asked)
        if is_known:
            return (first.node_id,)
        rows = [row for row in self.active if row.node_id in nodes]
        others = [
            row
            for row in self._gateways(reasons, asked)
            if row.node_id not in nodes
            and row is not first
            and len(self._that_fit(row, rows, asked)) == len(rows)
        ]
        return (first.node_id, *(row.node_id for row in others))

    def _that_fit(
        self, gateway: NodeRecord, rows: Sequence[NodeRecord], asked: Sequence[Asked]
    ) -> tuple[ProbePlan, ...]:
        """Return the plans of the nodes that ``mesh probe`` would ask together now."""
        plans = [plan for row in rows if not (plan := self._plan(gateway, row, asked)).refusals]
        while plans and plan_group(gateway.node.display, plans).is_refused:
            plans.pop()
        return tuple(plans)

    def _plan(self, gateway: NodeRecord, row: NodeRecord, asked: Sequence[Asked]) -> ProbePlan:
        last = last_asked(asked, gateway.node_id, row.node_id)
        inputs = command_inputs(
            self.cache_dir,
            self.lora,
            Asking(DmCommand.VER, NodeId.from_hex(row.node_id), row),
            gateway=gateway.node,
            gateway_record=gateway,
            public_keys=self.keys,
            learned=self.learned,
            now=self.now,
        )
        silent = left_out_finding(last, database=self.database, now=self.now)
        return plan_probe(inputs, _KINDS, no_node_info=silent)

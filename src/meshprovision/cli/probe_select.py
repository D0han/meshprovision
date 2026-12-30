"""Which nodes ``mesh probe`` asks, and the plan of each, from the database and the cache only.

A node named on the command line that cannot be asked refuses the run. Of a fleet, what cannot
be asked is left out and named. Of several nodes, those that cannot answer ``!ver`` are asked for
the rest. Reads only; names no transport.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from meshprovision.cli.dm_inputs import Asking, command_inputs
from meshprovision.cli.fleet_views import fleet_text, load_fleet_views
from meshprovision.cli.probe_asked import left_out_finding
from meshprovision.cli.probe_run import ProbeRequest
from meshprovision.db.fleet_select import select_fleets
from meshprovision.dm.ask import Peer
from meshprovision.dm.parse import DmCommand
from meshprovision.errors import NodeNotFoundError, SettingsError
from meshprovision.learn.asked import last_asked, read_asked
from meshprovision.learn.journal import database_name, read_entries
from meshprovision.node_match import missing_node_hint
from meshprovision.remote.probe_group import GroupPlan, LeftOutNode, plan_group
from meshprovision.remote.probe_plan import ProbeKind, ProbePlan, plan_probe

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from meshprovision.cli.common import CliContext
    from meshprovision.cli.probe_options import ProbeOptions
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.nodeid import NodeId
    from meshprovision.remote.dm_plan import DmInputs
    from meshprovision.remote.plan_types import Finding

__all__ = ["Book", "Planned", "plan_nodes", "read_book"]


@dataclass(frozen=True, slots=True)
class Book:
    """What of the database a probe goes by.

    Attributes:
        nodes: The rows of the nodes to ask.
        left_out: The nodes of a fleet that are not asked.
        gateway: The row of the gateway, ``None`` without one.
        rows: Every row, to name what a mistyped id may mean.
        keys: The recorded public keys, by ref.
        admins: The admins the template names.
    """

    nodes: tuple[NodeRecord, ...]
    left_out: tuple[LeftOutNode, ...]
    gateway: NodeRecord | None
    rows: tuple[NodeRecord, ...]
    keys: Mapping[str, bytes] = field(repr=False)
    admins: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Planned:
    """One node to ask.

    Attributes:
        row: Its row.
        plan: Its plan.
        inputs: What that was made from.
        no_node_info: Why node info is left out, ``None`` when it is not.
    """

    row: NodeRecord
    plan: ProbePlan
    inputs: DmInputs
    no_node_info: Finding | None

    def request(self, book: Book, options: ProbeOptions, gateway: NodeId) -> ProbeRequest:
        """Return what the sending half needs, for a plan that nothing refuses."""
        ref = "" if book.gateway is None else book.gateway.public_key_ref
        return ProbeRequest(
            inputs=self.inputs,
            kinds=options.kinds,
            version=options.version,
            gateway=Peer(gateway, book.keys.get(ref, b"")),
            target=Peer(self.row.node, book.keys.get(self.row.public_key_ref, b"")),
            wait=options.wait,
            no_node_info=self.no_node_info,
            may_drop_version=options.may_drop_version,
        )


def read_book(ctx: CliContext, options: ProbeOptions, gateway: NodeId) -> Book:
    """Read the rows, for reading only, and the admins of the template.

    Args:
        ctx: The shared CLI context.
        options: What was typed.
        gateway: The node whose radio asks.

    Raises:
        NodeNotFoundError: If a node to ask has no row.
        SettingsError: If nodes and fleets were named, or neither, a fleet is not known, or
            more nodes would be asked than ``--max-nodes`` allows.
    """
    if not options.nodes and not options.fleets:
        raise SettingsError(
            "Say which node to ask.", hint="Name its id, or a fleet with --fleet NAME."
        )
    admins = tuple(ctx.load_template().admin_nodes)
    with ctx.open_database() as db:
        rows = tuple(db.nodes.all())
        keys = dict(db.keys.public_key_map())
    nodes, left_out = _fleet_nodes(ctx, options, rows, gateway)
    if not options.fleets:
        nodes = _named_nodes(options.nodes, rows)
    if len(nodes) > options.max_nodes:
        raise SettingsError(
            f"{len(nodes)} nodes would be asked, and --max-nodes allows {options.max_nodes}. "
            "Nothing was sent.",
            hint=(
                f"Name fewer nodes, or give --max-nodes {len(nodes)}. An hour's airtime is enough "
                "for about 4 nodes on LONG_FAST."
            ),
        )
    gateway_row = next((row for row in rows if row.node == gateway), None)
    return Book(nodes, left_out, gateway_row, rows, keys, admins)


def _named_nodes(nodes: Sequence[NodeId], rows: Sequence[NodeRecord]) -> tuple[NodeRecord, ...]:
    by_node = {row.node: row for row in rows}
    unknown = [node for node in nodes if node not in by_node]
    if unknown:
        listed = ", ".join(node.display for node in unknown)
        verb, asks = ("is", "nodes that are") if len(unknown) == 1 else ("are", "nodes that are")
        hints = dict.fromkeys(missing_node_hint(node, rows) for node in unknown)
        raise NodeNotFoundError(
            f"{listed} {verb} not in the database; mesh only asks {asks}.",
            node_id=unknown[0].display,
            source="database",
            hint=" ".join(hints),
        )
    return tuple(by_node[node] for node in nodes)


def _fleet_nodes(
    ctx: CliContext, options: ProbeOptions, rows: Sequence[NodeRecord], gateway: NodeId
) -> tuple[tuple[NodeRecord, ...], tuple[LeftOutNode, ...]]:
    """Return the nodes of the fleets that can be asked, and the others."""
    if not options.fleets:
        return (), ()
    views = load_fleet_views(ctx, only=options.fleets, nodes=options.nodes, judges=False)
    nodes, left_out = [], []
    for row in select_fleets(rows, options.fleets, defined=views.scope.defined):
        if row.node == gateway:
            left_out.append(LeftOutNode(row.node.display, "gateway", "it is the gateway"))
        elif row.is_archived:
            left_out.append(LeftOutNode(row.node.display, "archived", "it is archived"))
        else:
            nodes.append(row)
    if not nodes:
        ctx.warn(f"No node of {fleet_text(options.fleets)} can be asked.")
    return tuple(nodes), tuple(left_out)


def plan_nodes(
    ctx: CliContext, book: Book, options: ProbeOptions, gateway: NodeId
) -> tuple[tuple[Planned, ...], GroupPlan]:
    """Plan the probe of each node, and of all together, from one look at the cache.

    Args:
        ctx: The shared CLI context.
        book: What the database says.
        options: What was typed.
        gateway: The node whose radio asks.

    Returns:
        The nodes, and the plan of the run; nodes with nothing left to ask are only in both
        when there is one node.
    """
    cache_dir = ctx.trusted_cache_dir(create=False)
    database = database_name(ctx.settings.db_path)
    learned, asked, now = read_entries(cache_dir, database), read_asked(cache_dir), time.time()
    lora = ctx.load_template().lora
    found = []
    for row in book.nodes:
        inputs = command_inputs(
            cache_dir,
            lora,
            Asking(DmCommand.VER, row.node, row),
            gateway=gateway,
            gateway_record=book.gateway,
            public_keys=book.keys,
            learned=learned,
            now=now,
        )
        silent = None
        if ProbeKind.NODE_INFO in options.kinds and not options.is_forced:
            last = last_asked(asked, gateway.hex, row.node.hex)
            silent = left_out_finding(last, database=database, now=now)
        plan = plan_probe(
            inputs,
            options.kinds,
            version=options.version,
            may_drop_version=options.may_drop_version,
            no_node_info=silent,
        )
        found.append(Planned(row, plan, inputs, silent))
    group = plan_group(
        gateway.display, [one.plan for one in found], book.left_out, wait=options.wait
    )
    if options.is_single:
        return tuple(found), group
    return tuple(one for one in found if one.plan in group.plans), group

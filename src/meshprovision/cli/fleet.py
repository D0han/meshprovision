"""``mesh fleet`` group -- ``list``, ``add``, ``set``, ``firmware``.

A fleet is a name in the ``Nodes`` sheet's ``fleet`` cell that groups
nodes: the ones on hilltops, the ones carried around, a friend's. The
``watch`` cell beside it says how closely one node is watched. These
commands read and write only those cells of the database (``add``: a new
row); they connect to no device and no data source. The rules for the two
values live in :mod:`meshprovision.fleet`, the work on the rows in
:mod:`meshprovision.db.fleets`. ``list`` also shows what ``fleets.yaml``
(:mod:`meshprovision.config.fleets`) says about each fleet. ``firmware`` is
in :mod:`meshprovision.cli.fleet_firmware`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import click
from rich import box
from rich.table import Table

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    new_node_id_callback,
    node_ids_callback,
    pass_cli,
)
from meshprovision.cli.db_discard import discard_extra_content_option, discarded_json
from meshprovision.cli.fleet_firmware import fleet_firmware
from meshprovision.cli.fleet_options import fleet_callback, name_callback
from meshprovision.cli.help_format import MeshGroup, examples
from meshprovision.cli.known_nodes import ADD_A_NODE
from meshprovision.cli.next_steps import print_next, typed_node
from meshprovision.config.fleets import read_fleets
from meshprovision.db.fleets import (
    FleetSummary,
    add_observed_node,
    apply_changes,
    plan_changes,
    refuse_existing_node,
    summarize_fleets,
)
from meshprovision.errors import TemplateValidationError
from meshprovision.fleet import Watch
from meshprovision.hints import after_fleet_add, after_fleet_list, after_fleet_set
from meshprovision.name_pattern import LONG_NAME_MAX_BYTES, SHORT_NAME_MAX_BYTES
from meshprovision.nodeid import is_always_reserved_id
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from collections.abc import Iterable

    from meshprovision.cli.common import CliContext
    from meshprovision.config.fleets import Fleets
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.nodeid import NodeId

__all__ = [
    "fleet",
    "fleet_add",
    "fleet_list",
    "fleet_set",
]

_ADD_EXIT_CODES: Final[str] = (
    "{node} will count as one of your nodes. While it was never heard, mesh status and mesh "
    "health exit 7; so does mesh status when it is {states}, and mesh health when its verdict "
    "is crit. To prevent that, watch it as quiet (--watch quiet, or watch: quiet for its fleet "
    "in fleets.yaml)."
)
"""What an added row does to the exit codes, unless it is watched as quiet."""

_ADD_QUIET: Final[str] = (
    "{node} is watched as quiet: it never changes the exit code of mesh status or mesh health."
)

_ADD_FAVORITE: Final[str] = (
    "mesh peers, also as the last step of mesh provision, will favorite {node} on every device "
    "that already holds it; such a favorite stays on the device. To prevent that, give fleet "
    "{fleet} manage: false in fleets.yaml first."
)
"""What an added row does to devices, when its fleet is one whose nodes are sent as peers."""


def _tell_side_effects(ctx: CliContext, node: NodeId, name: str, watch: Watch | None) -> None:
    """Say what other commands will do with a node about to be added.

    mesh peers sends the nodes of a defined fleet that is not ``manage:
    false``. A file that does not load is no reason to refuse a new row: it
    is warned of, and the fleet counts as one that is sent and that has no
    watch level.
    """
    rules, is_sent = None, True
    try:
        fleets = read_fleets(ctx.settings.template_path)
    except TemplateValidationError as exc:
        ctx.warn(f"Not using the fleets file: {exc.user_message}")
    else:
        rules = None if fleets is None else fleets.rules.get(name)
        is_sent = rules is not None and rules.manage
    level = watch or (Watch.NORMAL if rules is None else rules.watch)
    if level is Watch.QUIET:
        ctx.info(_ADD_QUIET.format(node=node.display))
    else:
        states = "offline, or only stale," if level is Watch.CRITICAL else "offline"
        ctx.warn(_ADD_EXIT_CODES.format(node=node.display, states=states))
    if is_sent:
        ctx.warn(_ADD_FAVORITE.format(node=node.display, fleet=name))


def _new_node_callback(ctx: click.Context, param: click.Parameter, value: str) -> NodeId:
    """Parse the id of a node to add, refusing one no node can have."""
    node = new_node_id_callback(ctx, param, value)
    assert node is not None  # noqa: S101 -- a required argument
    if is_always_reserved_id(node):
        raise click.BadParameter(f"{node.display} is an id no node can have.", param=param)
    return node


_watch_option = click.option(
    "--watch",
    type=click.Choice([level.value for level in Watch], case_sensitive=False),
    default=None,
    help=(
        "How closely to watch the node, whatever its fleet's default: critical = a stale "
        "node too makes mesh status exit 7, and most mesh health warnings are crit; "
        "quiet = it never changes their exit code."
    ),
)
_yes_option = click.option(
    "-y", "--yes", is_flag=True, default=False, help="Assume yes to the confirmation."
)
_json_option = click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)


@click.group(name="fleet", cls=MeshGroup, context_settings=CONTEXT_SETTINGS)
def fleet() -> None:
    """Group the database's nodes into fleets, and say which matter most."""


fleet.add_command(fleet_firmware)


_UNDEFINED: Final[dict[str, object]] = {"managed": None, "names": None, "watch": None}
"""What the file says about a fleet it does not define, or when there is none."""


def _rules(fleets: Fleets | None, name: str) -> dict[str, object]:
    """Describe what the fleets file says about one fleet."""
    rules = None if fleets is None else fleets.rules.get(name)
    return _UNDEFINED if rules is None else rules.summary()


def _rules_cells(rules: dict[str, object]) -> list[str]:
    """Render :func:`_rules` as the table's Managed, Names and Default watch cells."""
    managed = rules["managed"]
    return [
        "-" if managed is None else "yes" if managed else "no",
        str(rules["names"] or "-"),
        str(rules["watch"] or "-"),
    ]


def _summary_json(summary: FleetSummary) -> dict[str, object]:
    """Render one fleet's counts, without its name."""
    return {
        "active": summary.active,
        "archived": summary.archived,
        "watch_set": {level.value: count for level, count in summary.watch_set.items()},
    }


@fleet.command(name="list")
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of a table."
)
@pass_cli
@handle_cli_errors
def fleet_list(ctx: CliContext, *, json_output: bool) -> None:
    """List the fleets, with how many nodes each has.

    A fleet exists as soon as a node's row names it, or a fleets.yaml
    beside the template defines it; with such a file, the list also says
    what it sets for each. The Watch column counts the active nodes that
    carry a watch value themselves.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        TemplateValidationError: If there is a fleets file that is not
            valid (exit code 2).
    """
    defined = read_fleets(ctx.settings.template_path)
    names = () if defined is None else tuple(defined.rules)
    with ctx.open_database() as db:
        no_fleet, *fleets = summarize_fleets(db.nodes.all(), defined=names)

    if json_output:
        echo_json(
            {
                "fleets_path": None if defined is None else str(defined.path),
                "fleets": [
                    {
                        "fleet": entry.fleet,
                        **_rules(defined, entry.fleet),
                        **_summary_json(entry),
                    }
                    for entry in fleets
                ],
                "no_fleet": _summary_json(no_fleet),
            }
        )
        return

    has_loose_nodes = bool(no_fleet.active or no_fleet.archived)
    if not fleets and not has_loose_nodes:
        ctx.info(f"No nodes found. {ADD_A_NODE}")
        ctx.require_report_written()
        return

    table = Table(box=box.SIMPLE_HEAVY, header_style="bold")
    table.add_column("Fleet")
    if defined is not None:
        for heading in ("Managed", "Names", "Default watch"):
            table.add_column(heading)
    table.add_column("Active", justify="right")
    table.add_column("Archived", justify="right")
    table.add_column("Watch")
    for entry in (*fleets, *((no_fleet,) if has_loose_nodes else ())):
        counts = [f"{count} {level}" for level, count in entry.watch_set.items() if count]
        table.add_row(
            terminal_safe(entry.fleet) or "(none)",
            *([] if defined is None else _rules_cells(_rules(defined, entry.fleet))),
            str(entry.active),
            str(entry.archived),
            ", ".join(counts) or "-",
        )
    ctx.err.print(table, markup=False, highlight=False)
    unknown = [entry.fleet for entry in fleets if entry.fleet not in names]
    if defined is not None and unknown:
        ctx.info(f"Not in {defined.path}: {', '.join(unknown)}")
    ctx.require_report_written()
    print_next(ctx, after_fleet_list(loose_nodes=no_fleet.active, has_fleets=bool(fleets)))


@fleet.command(
    name="add",
    epilog=examples(
        "mesh fleet add cafe0001 --long-name Bob-Mobile --fleet friends --watch quiet",
    ),
)
@click.argument("node_id", metavar="NODE", callback=_new_node_callback)
@click.option(
    "--fleet",
    "fleet_name",
    metavar="NAME",
    required=True,
    callback=fleet_callback,
    help="The fleet the node belongs to.",
)
@click.option(
    "--short-name",
    default="",
    callback=name_callback,
    help=f"The node's short name, at most {SHORT_NAME_MAX_BYTES} bytes.",
)
@click.option(
    "--long-name",
    default="",
    callback=name_callback,
    help=f"The node's long name, at most {LONG_NAME_MAX_BYTES} bytes.",
)
@_watch_option
@_yes_option
@discard_extra_content_option
@_json_option
@pass_cli
@handle_cli_errors
def fleet_add(
    ctx: CliContext,
    *,
    node_id: NodeId,
    fleet_name: str,
    short_name: str,
    long_name: str,
    watch: str | None,
    yes: bool,
    discard_extra_content: bool,
    json_output: bool,
) -> None:
    """Add a node you cannot connect to, such as a friend's.

    Creates an observed row, so mesh provision leaves the node alone
    unless run with --enroll. For a node you can connect to, use mesh
    adopt, which reads its facts.

    From then on it counts as one of your nodes. While it was never heard,
    mesh status and mesh health exit 7; so does mesh status when it is
    offline, and mesh health when its verdict is crit. With --watch quiet,
    or in a fleet that fleets.yaml gives watch: quiet, it never changes
    their exit code.
    If fleets.yaml defines its fleet, without manage: false, mesh peers,
    also as the last step of mesh provision, favorites it on every device
    that already holds it; such a favorite stays on the device.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node to add.
        fleet_name: Its fleet, from ``--fleet``.
        short_name: Its short name, from ``--short-name``.
        long_name: Its long name, from ``--long-name``.
        watch: Its watch value, from ``--watch``.
        yes: Whether to assume yes to the confirmation, from ``-y``/``--yes``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        DuplicateNodeError: If the node already has a row (exit code 4).
        click.Abort: If the operator declines the confirmation prompt.
    """
    ctx = ctx.with_assume_yes(yes)
    with ctx.open_database(for_write=True, discard_extra_content=discard_extra_content) as db:
        refuse_existing_node(db.nodes, node_id, fleet=fleet_name)
        _tell_side_effects(ctx, node_id, fleet_name, None if watch is None else Watch(watch))
        question = f"Add {node_id.display} to fleet {fleet_name}, as an observed node?"
        if not ctx.confirm(question, default=False):
            raise click.Abort()
        record = add_observed_node(
            db.nodes,
            node_id,
            fleet=fleet_name,
            watch=watch or "",
            short_name=short_name,
            long_name=long_name,
        )
        db.db.save()

    ctx.success(f"Added {node_id.display} to fleet {fleet_name}.")
    if json_output:
        echo_json(
            {
                "node_id": record.node_id,
                "short_name": record.short_name,
                "long_name": record.long_name,
                "management": record.management.value,
                "fleet": record.fleet,
                "watch": record.watch,
                "discarded_extra_content": discarded_json(db.discarded),
            }
        )
    print_next(ctx, after_fleet_add(typed_node(node_id)), json_output=json_output)


def _named(records: Iterable[NodeRecord]) -> str:
    """List some nodes by id, for a message."""
    return ", ".join(record.node.display for record in records)


@fleet.command(
    name="set",
    epilog=examples(
        "mesh fleet set deadbe01 deadbe02 --fleet hills",
        "mesh fleet set deadbe01 --watch critical",
    ),
)
@click.argument("node_ids", metavar="NODE...", nargs=-1, required=True, callback=node_ids_callback)
@click.option(
    "--fleet",
    "fleet_name",
    metavar="NAME",
    default=None,
    callback=fleet_callback,
    help="Move the nodes to this fleet.",
)
@click.option("--no-fleet", is_flag=True, default=False, help="Take the nodes out of their fleet.")
@_watch_option
@click.option(
    "--no-watch",
    is_flag=True,
    default=False,
    help="Empty the nodes' own watch level: their fleet's default applies again.",
)
@_yes_option
@discard_extra_content_option
@_json_option
@pass_cli
@handle_cli_errors
def fleet_set(
    ctx: CliContext,
    *,
    node_ids: tuple[NodeId, ...],
    fleet_name: str | None,
    no_fleet: bool,
    watch: str | None,
    no_watch: bool,
    yes: bool,
    discard_extra_content: bool,
    json_output: bool,
) -> None:
    """Set the fleet, the watch value, or both, of nodes in the database.

    Nothing else on their rows changes. If one NODE is not in the
    database, or is archived, none is changed.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_ids: The nodes to change.
        fleet_name: Their new fleet, from ``--fleet``.
        no_fleet: Whether to empty their fleet, from ``--no-fleet``.
        watch: Their new watch value, from ``--watch``.
        no_watch: Whether to empty their watch value, from ``--no-watch``.
        yes: Whether to assume yes to the confirmation, from ``-y``/``--yes``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        click.UsageError: If no change is asked for, or both an option and
            its ``--no-`` form are given.
        NodeNotFoundError: If a node has no row (exit code 3).
        NodeArchivedError: If a node is archived (exit code 5).
        click.Abort: If the operator declines the confirmation prompt.
    """
    if fleet_name is not None and no_fleet:
        raise click.UsageError("Pass either --fleet or --no-fleet, not both.")
    if watch is not None and no_watch:
        raise click.UsageError("Pass either --watch or --no-watch, not both.")
    new_fleet = "" if no_fleet else fleet_name
    new_watch = "" if no_watch else watch
    if new_fleet is None and new_watch is None:
        raise click.UsageError("Nothing to set: pass --fleet, --no-fleet, --watch or --no-watch.")
    what = ", ".join(
        [
            *(["no fleet"] if no_fleet else []),
            *([f"fleet {fleet_name}"] if fleet_name is not None else []),
            *(["no watch level"] if no_watch else []),
            *([f"watch {watch}"] if watch is not None else []),
        ]
    )
    ctx = ctx.with_assume_yes(yes)
    with ctx.open_database(for_write=True, discard_extra_content=discard_extra_content) as db:
        changes = plan_changes(db.nodes, node_ids, fleet=new_fleet, watch=new_watch)
        changed = [change.after for change in changes if change.changed]
        if changed:
            if not ctx.confirm(f"Set {what} on {_named(changed)}?", default=False):
                raise click.Abort()
            apply_changes(db.nodes, changes)
            db.db.save()

    unchanged = [change.after for change in changes if not change.changed]
    if changed:
        ctx.success(f"Set {what} on {_named(changed)}.")
    if unchanged:
        ending = "." if changed else "; nothing to do."
        ctx.info(f"Already so: {_named(unchanged)}{ending}")
    if json_output:
        echo_json(
            {
                "nodes": [
                    {
                        "node_id": change.after.node_id,
                        "fleet": change.after.fleet,
                        "watch": change.after.watch,
                        "changed": change.changed,
                    }
                    for change in changes
                ],
                "discarded_extra_content": discarded_json(db.discarded),
            }
        )
    if changed:
        print_next(ctx, after_fleet_set(fleet_name), json_output=json_output)

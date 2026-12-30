"""``mesh health`` -- per-node health and importance, read-only toward every device.

What the sources said of a node's firmware and hardware may update its database row, in
:mod:`meshprovision.cli.learning` alone. Like ``mesh status`` (see
:mod:`meshprovision.cli.status`), this module MUST NOT
reference ``OdsDatabase``, ``NodeRepository``, ``KeyRepository``,
``atomic_writer``, ``known_good``, ``pending_keys``,
:meth:`meshprovision.cli.common.CliContext.open_database`, or any
``save``/``replace``/``upsert``/``delete`` name; everything flows through
:func:`meshprovision.health.report.run_health`, which never writes the
database. Besides the HTTP cache and the lorastats region list and memo,
the only files it writes are the per-node health histories in the cache
directory.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from typing import TYPE_CHECKING

import click

from meshprovision.cli.command_text import invocation_globals
from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json_text,
    expected_interval_option,
    handle_cli_errors,
    node_ids_callback,
    pass_cli,
    template_hints,
)
from meshprovision.cli.fleet_views import fleet_filter_option, fleet_text, load_fleet_views
from meshprovision.cli.help_format import MeshCommand
from meshprovision.cli.known_nodes import print_if_unknown
from meshprovision.cli.learning import SourceLearner, source_record_option
from meshprovision.cli.next_steps import print_next
from meshprovision.datasources.lorastats_regions import RegionList
from meshprovision.errors import SettingsError
from meshprovision.health import render
from meshprovision.health.report import DEFAULT_DAYS, MAX_DAYS, HealthOptions, run_health
from meshprovision.hints import after_recorded, after_stale
from meshprovision.status.watch import unheard_critical

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.nodeid import NodeId

__all__ = ["health"]


@click.command(name="health", cls=MeshCommand, context_settings=CONTEXT_SETTINGS)
@click.argument("nodes", nargs=-1, callback=node_ids_callback, metavar="[NODE]...")
@fleet_filter_option(
    help_text="Report on the active nodes of this fleet only (repeatable; not with NODE)."
)
@click.option(
    "--days",
    type=click.IntRange(1, MAX_DAYS),
    default=DEFAULT_DAYS,
    show_default=True,
    help="Window of the local history to judge, in days.",
)
@click.option(
    "--no-fetch",
    "no_fetch",
    is_flag=True,
    default=False,
    help="Ask nothing: use the local history and the database only.",
)
@click.option(
    "--refresh",
    is_flag=True,
    default=False,
    help=(
        "Refresh the history even if it was refreshed in the last 10 minutes "
        "(still at most once a minute per node)."
    ),
)
@expected_interval_option(
    help_text=(
        "Expect every reported node every HOURS (at most 48) instead of learning it "
        "from its history, the template or its role (as mesh status does)."
    )
)
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of text."
)
@source_record_option
@pass_cli
@handle_cli_errors
def health(
    ctx: CliContext,
    *,
    nodes: tuple[NodeId, ...],
    fleets: tuple[str, ...],
    days: int,
    no_fetch: bool,
    refresh: bool,
    expected_interval: float | None,
    json_output: bool,
    record: bool | None,
) -> None:
    """Judge each node's health and importance from lorastats packet reports.

    Without NODE: every active node of the database, one row each. With
    NODE (one or more): those nodes in detail, including a check of what
    each uplinked as an MQTT gateway. Keeps a 30-day history per node in
    the cache directory, and like mesh status writes a newer firmware
    version from the sources, or a hardware model where none is recorded, to
    the node's row (not with --no-record). Never writes to any device. A
    node the stored mesh network key data hears on its firmware 2.8
    key-derived id gets a renumber hint below the Keys line (stored key
    data only; the exit code does not change). Exits 7 when a node's verdict
    is crit or a source failed; for a node watched as critical most warnings
    are crit, and one watched as quiet never counts (see mesh fleet).

    Args:
        ctx: The shared CLI context.
        nodes: Node ids to report on in detail; empty means every active node.
        fleets: The fleets to report on, from ``--fleet``; empty means all.
        days: The window, from ``--days``.
        no_fetch: Ask nothing, from ``--no-fetch``.
        refresh: Refresh within the 10-minute interval, from ``--refresh``.
        expected_interval: Every node's expected interval, in hours, from
            ``--expected-interval``.
        json_output: Emit JSON, from ``--json``.
        record: Whether the database takes over what the sources say, from
            ``--record``/``--no-record``.

    Raises:
        SettingsError: If ``--refresh`` is given with ``--no-fetch``, or
            ``--fleet`` with nodes or for a fleet that is not known.
        SystemExit: With exit code 7 when a node that is not quiet is
            critical or unseen, or a source or refresh failed.
    """
    if refresh and no_fetch:
        raise SettingsError("--refresh has no effect with --no-fetch.", hint="Drop one of the two.")
    regions = ctx.settings.lorastats_regions or ()
    template = ctx.read_template_quietly()
    interval_of_template, preset_of_template = template_hints(template)
    views = load_fleet_views(ctx, only=fleets, template=template, nodes=nodes)
    options = HealthOptions(
        days=days,
        fetch=not no_fetch,
        refresh=refresh,
        gateway_checks=bool(nodes),
        node_ids=tuple(dict.fromkeys(nodes)),
        regions=regions,
        region_list=None if regions else RegionList(region_option=False),
        force_refresh=ctx.force_refresh,
        expected_interval=None if expected_interval is None else timedelta(hours=expected_interval),
        template_interval=interval_of_template,
        template_preset=preset_of_template,
        fleets=views.scope,
    )
    with ctx.http_client(sends=not no_fetch) as client:
        report = run_health(ctx.settings, options, client=client)
        report = dataclasses.replace(report, command_options=invocation_globals())
    for warning in views.warnings(health.node.fleet or "" for health in report.nodes):
        ctx.warn(warning)
    if not report.nodes and fleets:
        ctx.info(f"No active nodes in {fleet_text(fleets)}: nothing to assess.")
    elif not report.nodes:
        ctx.info(
            f"No active nodes in {ctx.settings.db_path}: nothing to assess. Add one with "
            "`mesh adopt` or `mesh provision`, or point --db-path at your database."
        )
    for health in report.nodes:
        if health.node.record is None:
            ctx.warn(
                f"{health.node.node_id.display} is not in the database; it is assessed "
                "from the sources and its history alone."
            )
    print_if_unknown(ctx, *nodes, only_close=True)
    judged = [health.node for health in report.nodes]
    learner = SourceLearner(ctx, record)
    learned = learner.learn(
        () if report.status is None else report.status.observations,
        {node.node_id: node.record for node in judged if node.record is not None},
    )
    if json_output:
        echo_json_text(learned.add_to(render.health_to_json_dict(report)))
    elif report.nodes:
        render.render_console(report, console=ctx.out, detail=bool(nodes))
    learner.say(learned, json_output=json_output)
    hints = (
        *after_stale(unheard_critical(judged), from_status=False),
        *(after_recorded() if learned.has_recorded else ()),
    )
    print_next(ctx, hints, json_output=json_output)
    code = report.exit_code()
    if code:
        raise SystemExit(code)

"""``mesh fleet firmware``: each node's firmware, and which are behind (part of ``mesh fleet``).

Reads the database, and the ``fleets.yaml`` beside the template only when a
row or ``--fleet`` names a fleet, and for the hints the notes of ``mesh dm seed``; no
device, no radio and no network. The
latest version is one the operator read somewhere, or the newest in the
database. Registered in :mod:`meshprovision.cli.fleet`; the comparison is in
:mod:`meshprovision.fleet_firmware`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import click
from rich import box
from rich.cells import cell_len
from rich.table import Table

from meshprovision.cli.common import CONTEXT_SETTINGS, echo_json, handle_cli_errors, pass_cli
from meshprovision.cli.fleet_views import fleet_filter_option, fleet_text, load_fleet_views
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.known_nodes import ADD_A_NODE
from meshprovision.cli.next_steps import print_next
from meshprovision.db.fleet_select import select_fleets
from meshprovision.db.schema import ManagementMode
from meshprovision.dm.seeds import active_seeds
from meshprovision.errors import SettingsError
from meshprovision.firmware import FirmwareOrigin, fork_build_time, is_fork_build
from meshprovision.fleet_firmware import LatestSource, report_firmware
from meshprovision.hints_dm import FirmwareRow, after_firmware
from meshprovision.nodeid import NODE_ID_HEX_WIDTH
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.fleet_firmware import FirmwareReport, NodeFirmware

__all__ = ["fleet_firmware"]

_UNKNOWN: Final[str] = "unknown"
"""Shown for a version or LoRaOTA support that nothing recorded tells."""

_COLUMN_WIDTHS: Final[dict[str, int | None]] = {
    "Node": NODE_ID_HEX_WIDTH,
    "Short": len("Short"),
    "Fleet": None,
    "Build": None,
    "Version": len("2.8.4.2612262108"),
    "Origin": len(FirmwareOrigin.UPSTREAM),
    "Boot\nloader": len("255.9.9"),
    "LoRa\nOTA": len(_UNKNOWN),
    "Behind": len("Behind"),
}
"""The table's columns, and the width up to which each stays on one line.

``None``: it gives way first. Together they leave room for both such columns
at :data:`_ONE_LINE_MIN_WIDTH`.
"""

_ONE_LINE_MIN_WIDTH: Final[int] = 80
"""The narrowest terminal that has room for :data:`_COLUMN_WIDTHS`; below it all cells wrap."""

_BEHIND: Final[dict[bool | None, str]] = {True: "yes", False: "no", None: "-"}


def _latest_callback(ctx: click.Context, param: click.Parameter, value: str | None) -> str | None:
    """Parse ``--latest``, failing as a usage error on text that is no fork version."""
    del ctx
    if value is None:
        return None
    if not is_fork_build(value):
        raise click.BadParameter(
            f"{value!r} is not a version of the fork: X.Y.Z and ten digits, "
            "such as 2.8.4.2612262108.",
            param=param,
        )
    if fork_build_time(value) is None:
        raise click.BadParameter(
            f"{value!r} does not end in a date and time: the ten digits are year, month, "
            "day, hour and minute (yyMMddHHmm), in UTC.",
            param=param,
        )
    return value.strip().removeprefix("v")


@click.command(
    name="firmware",
    cls=MeshCommand,
    epilog=examples(
        "mesh fleet firmware --fleet hills",
    ),
    context_settings=CONTEXT_SETTINGS,
)
@fleet_filter_option(help_text="Report on the active nodes of this fleet only (repeatable).")
@click.option(
    "--latest",
    metavar="VERSION",
    default=None,
    callback=_latest_callback,
    help=(
        "The latest version of the fork, such as 2.8.4.2612262108. "
        "Default: the newest one in the database."
    ),
)
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of a table."
)
@pass_cli
@handle_cli_errors
def fleet_firmware(
    ctx: CliContext, *, fleets: tuple[str, ...], latest: str | None, json_output: bool
) -> None:
    """Show each node's firmware, and which nodes are behind.

    Lists what the database has of every active node: its build,
    version, bootloader and whether the build takes updates over LoRa
    (LoRaOTA). It asks no node and no website, so a version is the one
    last recorded.

    Behind is said only of versions of the nightly fork, which end in the
    date and time of their commit. An upstream version ends in a commit hash and is
    never compared.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        fleets: The fleets to report on, from ``--fleet``; empty means all.
        latest: The version to compare with, from ``--latest``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        SettingsError: If ``--fleet`` names a fleet that is not known.
    """
    with ctx.open_database() as db:
        records = db.nodes.all()
    chosen = records
    if fleets or any(record.fleet for record in records):
        views = load_fleet_views(ctx, only=fleets, judges=False)
        if fleets:
            chosen = select_fleets(records, fleets, defined=views.scope.defined)
        active = [record.fleet for record in chosen if not record.is_archived]
        for warning in views.warnings(active):
            ctx.warn(warning)
    report = report_firmware(chosen, records, latest=latest)
    if report.newer_than_latest:
        named = ", ".join(node.record.node.display for node in report.newer_than_latest)
        ctx.warn(f"These nodes run a newer fork version than --latest {report.latest}: {named}")

    if json_output:
        echo_json(
            {
                "latest_version": report.latest,
                "latest_source": report.latest_source,
                "nodes": [_node_json(node) for node in report.nodes],
            }
        )
        return

    if not report.nodes:
        ctx.info(
            f"No active nodes in {fleet_text(fleets)}."
            if fleets
            else f"No active nodes found. {ADD_A_NODE}"
        )
        ctx.require_report_written()
        return
    ctx.err.print(_table(report, ctx.err.width), markup=False, highlight=False)
    ctx.info(_summary(report))
    ctx.require_report_written()
    print_next(ctx, after_firmware(_hint_rows(report), seed_active=_may_be_seeding(ctx)))


def _hint_rows(report: FirmwareReport) -> list[FirmwareRow]:
    """Reduce the nodes to what decides how one catches up."""
    return [
        FirmwareRow(
            node=node.record.node_id,
            build_env=node.record.build_env,
            version=node.record.firmware_version,
            behind=node.behind,
            managed=node.record.management is ManagementMode.TEMPLATE,
        )
        for node in report.nodes
    ]


def _may_be_seeding(ctx: CliContext) -> bool:
    """Whether a firmware transfer is noted as running, or the notes cannot be read."""
    try:
        return active_seeds(ctx.trusted_cache_dir(create=False)) != ()
    except SettingsError:
        return True


def _node_json(node: NodeFirmware) -> dict[str, object]:
    """Render one node for ``--json``."""
    record = node.record
    return {
        "node_id": record.node_id,
        "short_name": record.short_name,
        "long_name": record.long_name,
        "fleet": record.fleet,
        "build_env": record.build_env,
        "firmware_version": record.firmware_version,
        "origin": node.origin,
        "bootloader_version": record.bootloader_version,
        "lora_ota": record.lora_ota or _UNKNOWN,
        "behind": node.behind,
    }


def _table(report: FirmwareReport, width: int) -> Table:
    """Render the nodes, with a Fleet column when one is in a fleet.

    Every cell too long for its column wraps; none is cut short, as the end
    of a version is the part that is compared.
    """
    rows = [_cells(node) for node in report.nodes]
    table = Table(box=box.SIMPLE_HEAVY, header_style="bold", padding=0)
    shown = [
        index
        for index, heading in enumerate(_COLUMN_WIDTHS)
        if heading != "Fleet" or any(node.record.fleet for node in report.nodes)
    ]
    headings = tuple(_COLUMN_WIDTHS.items())
    for index in shown:
        heading, limit = headings[index]
        fits = limit is not None and all(cell_len(row[index]) <= limit for row in rows)
        is_whole = heading == "Node" or (fits and width >= _ONE_LINE_MIN_WIDTH)
        table.add_column(heading, no_wrap=is_whole, overflow="fold")
    for row in rows:
        table.add_row(*(row[index] for index in shown))
    return table


def _cells(node: NodeFirmware) -> tuple[str, ...]:
    """Render one node's cells, one per :data:`_COLUMN_WIDTHS` entry."""
    record = node.record
    return (
        record.node_id,
        terminal_safe(record.short_name) or "-",
        terminal_safe(record.fleet) or "-",
        terminal_safe(record.build_env) or "-",
        terminal_safe(record.firmware_version) or _UNKNOWN,
        node.origin.value,
        terminal_safe(record.bootloader_version) or "-",
        record.lora_ota or _UNKNOWN,
        _BEHIND[node.behind],
    )


def _summary(report: FirmwareReport) -> str:
    """Say how many fork nodes are behind, and behind what."""
    fork = [node for node in report.nodes if node.origin is FirmwareOrigin.FORK]
    if not fork:
        return "None of these nodes has a fork version recorded: nothing to compare."
    behind = sum(node.behind is True for node in fork)
    is_given = report.latest_source is LatestSource.OPTION
    origin = " (--latest)" if is_given else ", the newest in the database"
    return f"{behind} of {len(fork)} fork node(s) behind {report.latest}{origin}."

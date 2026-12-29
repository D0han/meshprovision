"""``mesh db list``: the ``Nodes`` sheet's rows as a table or JSON (part of ``mesh db``).

Reads the database, and the ``fleets.yaml`` beside the template only when a
row or ``--fleet`` names a fleet; no device and no data source. Registered in
:mod:`meshprovision.cli.db_cmd`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click
from rich import box
from rich.table import Table

from meshprovision.cli.common import CONTEXT_SETTINGS, echo_json, handle_cli_errors, pass_cli
from meshprovision.cli.fleet_views import fleet_filter_option, fleet_text, load_fleet_views
from meshprovision.cli.help_format import MeshCommand
from meshprovision.cli.known_nodes import ADD_A_NODE
from meshprovision.db import schema
from meshprovision.db.fleet_select import select_fleets
from meshprovision.nodeid import NODE_ID_HEX_WIDTH
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext

__all__ = ["db_list"]


@click.command(name="list", cls=MeshCommand, context_settings=CONTEXT_SETTINGS)
@fleet_filter_option(help_text="List the nodes of this fleet only, archived ones too (repeatable).")
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of a table."
)
@pass_cli
@handle_cli_errors
def db_list(ctx: CliContext, *, fleets: tuple[str, ...], json_output: bool) -> None:
    """List every node recorded in the database, with no device or network dependency.

    The offline counterpart to ``mesh status``: a plain dump of the
    ``Nodes`` sheet's own content -- for when an operator just wants to
    see what's recorded without opening the ``.ods`` by hand, without
    ``MESHPROVISION_CONTACT`` configured, or without any of the fleet
    actually reachable over the network.

    Its ten columns need a wide terminal: piped, or below about 150
    columns, long cells are cut short (node ids never are). Set COLUMNS,
    as in COLUMNS=200 mesh db list, or use --json, which also gives each
    node's notes, firmware build, fleet and watch level. A Fleet column is
    added when a listed node is in a fleet.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        fleets: The fleets to list, from ``--fleet``; empty means every node.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        SettingsError: If ``--fleet`` names a fleet that is not known.
    """
    with ctx.open_database() as db:
        records = db.nodes.all()
    if fleets or any(record.fleet for record in records):
        views = load_fleet_views(ctx, only=fleets, judges=False)
        if fleets:
            records = select_fleets(records, fleets, defined=views.scope.defined)
        for warning in views.warnings(record.fleet for record in records):
            ctx.warn(warning)

    if json_output:
        echo_json(
            {
                "nodes": [
                    {
                        "node_id": record.node_id,
                        "short_name": record.short_name,
                        "long_name": record.long_name,
                        "hw_model": record.hw_model,
                        "firmware_type": record.firmware_type.value,
                        "firmware_version": record.firmware_version,
                        "management": record.management.value,
                        "region": record.region,
                        "role": record.role,
                        "authorized_admin_keys": list(record.authorized_admin_keys),
                        "notes": record.notes,
                        "archived_at": (
                            None
                            if record.archived_at is None
                            else schema.utc_timestamp(record.archived_at)
                        ),
                        "build_env": record.build_env,
                        "bootloader_version": record.bootloader_version,
                        "lora_ota": record.lora_ota or "",
                        "fleet": record.fleet,
                        "watch": record.watch,
                    }
                    for record in records
                ]
            }
        )
        return

    if not records:
        ctx.info(
            f"No nodes in {fleet_text(fleets)}." if fleets else f"No nodes found. {ADD_A_NODE}"
        )
        ctx.require_report_written()
        return

    table = Table(box=box.SIMPLE_HEAVY, header_style="bold")
    table.add_column("Node", no_wrap=True, min_width=NODE_ID_HEX_WIDTH)
    table.add_column("Short")
    table.add_column("Long")
    table.add_column("Mgmt")
    table.add_column("HW model")
    table.add_column("Firmware")
    table.add_column("Region")
    table.add_column("Role")
    table.add_column("Admin keys")
    table.add_column("Archived")
    with_fleet = any(record.fleet for record in records)
    if with_fleet:
        table.add_column("Fleet")
    for record in records:
        table.add_row(
            record.node_id,
            terminal_safe(record.short_name) if record.short_name else "-",
            terminal_safe(record.long_name) if record.long_name else "-",
            record.management.value,
            record.hw_model or "-",
            terminal_safe(record.firmware_version) if record.firmware_version else "-",
            record.region or "-",
            record.role or "-",
            ", ".join(record.authorized_admin_keys) or "-",
            schema.utc_timestamp(record.archived_at) if record.archived_at else "-",
            *((terminal_safe(record.fleet) or "-",) if with_fleet else ()),
        )
    ctx.err.print(table, markup=False, highlight=False)
    ctx.require_report_written()

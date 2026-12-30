"""``mesh dm install`` -- make a node install the firmware image it received by LoRa.

It is planned, charged and sent as ``mesh dm ask`` sends a question
(:func:`meshprovision.cli.dm_ask.run_command`), which also asks the person at the terminal
first. The node reboots. This module names no send API and opens no connection
(``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    handle_cli_errors,
    node_id_callback,
    pass_cli,
)
from meshprovision.cli.dm_ask import (
    dry_run_option,
    gateway_option,
    require_mode,
    run_command,
    transmit_option,
)
from meshprovision.cli.dm_options import json_option
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.transport import TransportOptions, transport_options
from meshprovision.dm.parse import DmCommand
from meshprovision.provisioning.connection import Transport

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.nodeid import NodeId

__all__ = ["dm_install"]


@click.command(
    name="install",
    cls=MeshCommand,
    epilog=examples(
        "mesh dm install deadbe02 --gateway deadbe0a --dry-run",
        "mesh dm install deadbe02 --gateway deadbe0a --host 192.0.2.10 --transmit",
    ),
    context_settings=CONTEXT_SETTINGS,
)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@gateway_option
@dry_run_option
@transmit_option
@json_option
@transport_options
@pass_cli
@handle_cli_errors
def dm_install(
    ctx: CliContext,
    *,
    node_id: NodeId,
    gateway: NodeId,
    dry_run: bool,
    transmit: bool,
    json_output: bool,
    port: str | None,
    ble_address: str | None,
    ble_scan: bool,
    host: str | None,
    interface: str | None,
    timeout: int,
    ble_scan_timeout: float,
) -> None:
    """Make NODE install the firmware image it received, and reboot.

    NODE cannot be reached for about a minute then. If the install fails, it
    may stay silent until somebody goes there with a USB cable. mesh warns
    when the image is older than what NODE runs.

    Needs an answer of NODE to mesh dm ask NODE ota from the last hour that
    says ready, with every part there. --dry-run says whether the command
    would be allowed. --transmit first shows that answer and asks you to type
    NODE's short name, at a terminal: no option answers that. Then it sends
    the command once over the radio, as mesh dm ask does. It does not look whether the
    install worked: ask NODE for ver after a minute.

    Exit code 5 when a rule refuses the command, there is no terminal, or no
    reply came.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node that is to install its image.
        gateway: The node whose radio sends the command, from ``--gateway``.
        dry_run: Estimate only, from ``--dry-run``.
        transmit: Send it, from ``--transmit``.
        json_output: Whether to emit JSON, from ``--json``.
        port: Serial port, from ``--port``.
        ble_address: BLE address, from ``--ble-address``.
        ble_scan: Whether to scan for BLE devices, from ``--ble-scan``.
        host: TCP host, from ``--host``.
        interface: The transport to force, from ``--interface``.
        timeout: Connect timeout in seconds, from ``--timeout``.
        ble_scan_timeout: BLE scan duration, from ``--ble-scan-timeout``.

    Raises:
        SettingsError: As ``mesh dm ask`` (exit code 2).
        NonInteractiveError: Without a terminal to confirm on (exit code 5).
        click.Abort: If the name typed is not NODE's (exit code 130).
        ConnectionFailedError: As ``mesh dm ask`` (exit code 5).
        CacheError: If the reply cannot be stored; it is printed first (exit
            code 3).
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP (exit code 130).
        SystemExit: With exit code 5 when a rule refuses the command, or no
            reply came.
    """
    require_mode(dry_run=dry_run, transmit=transmit, command="install")
    run_command(
        ctx,
        DmCommand.INSTALL,
        node_id=node_id,
        gateway=gateway,
        transmit=transmit,
        options=TransportOptions(
            interface=Transport(interface) if interface is not None else None,
            port=port,
            ble_address=ble_address,
            ble_scan=ble_scan,
            host=host,
            timeout=timeout,
            ble_scan_timeout=ble_scan_timeout,
        ),
        json_output=json_output,
    )

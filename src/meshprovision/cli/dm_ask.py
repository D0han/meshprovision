"""``mesh dm ask`` -- plan one admin command to a node, and with ``--transmit`` send it.

The plan is offline: the template, the database, the local health history and the airtime
journal. ``--dry-run`` prints it and stops there. ``--transmit`` applies the same rules
first; only a command none of them refuses goes on to :mod:`meshprovision.cli.dm_transmit`,
the one module that connects and sends. This one names no send API and opens no connection
(``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    node_id_callback,
    pass_cli,
)
from meshprovision.cli.dm import _CommandType, _json_option
from meshprovision.cli.dm_transmit import AskRequest, not_sent_json, transmit_command
from meshprovision.cli.help_format import MeshCommand
from meshprovision.cli.remote_facts import air_util_tx, destination_facts, gateway_facts
from meshprovision.cli.transport import TransportOptions, transport_options
from meshprovision.db.locking import is_lock_available
from meshprovision.dm.airtime import read_journal
from meshprovision.dm.ask import Peer
from meshprovision.dm.parse import DmCommand
from meshprovision.errors import ExitCode, SettingsError
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.provisioning.connection import Transport
from meshprovision.remote.dm_plan import DmInputs, plan_dm
from meshprovision.remote.dm_render import dm_plan_to_json, render_dm_text

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.nodeid import NodeId

__all__ = ["TRANSMITTABLE", "dm_ask"]

TRANSMITTABLE: Final[frozenset[DmCommand]] = frozenset({DmCommand.VER, DmCommand.HELP})
"""The commands ``--transmit`` sends; the others can only be planned so far."""


def _require_mode(command: DmCommand, *, dry_run: bool, transmit: bool) -> None:
    """Refuse anything but one of the two modes, and a command that cannot be sent yet.

    Raises:
        SettingsError: If neither or both are given, or for ``--transmit`` with a command
            outside :data:`TRANSMITTABLE`, or where two runs cannot be kept from
            charging the airtime journal at the same time.
    """
    if dry_run and transmit:
        raise SettingsError("Give --dry-run or --transmit, not both.")
    if not dry_run and not transmit:
        raise SettingsError(
            "mesh dm ask needs --dry-run or --transmit.",
            hint="--dry-run prints an estimate; --transmit sends the command over the radio.",
        )
    if transmit and command not in TRANSMITTABLE:
        raise SettingsError(
            f"--transmit is not available in this version for {command.value}, only for "
            f"{' and '.join(sorted(TRANSMITTABLE, reverse=True))}.",
            hint="Use --dry-run for the estimate, and send the command from the phone app.",
        )
    if transmit and not is_lock_available():
        raise SettingsError(
            "--transmit is not available on this system: it has no file locks (POSIX fcntl), "
            "so two runs at once could each send a command the airtime rules allow only once.",
            hint="Use --dry-run for the estimate, and send the command from the phone app.",
        )


@click.command(name="ask", cls=MeshCommand, context_settings=CONTEXT_SETTINGS)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@click.argument(
    "command", metavar="COMMAND", type=_CommandType(list(DmCommand), case_sensitive=False)
)
@click.option(
    "--gateway",
    callback=node_id_callback,
    required=True,
    metavar="NODE",
    help=(
        "The database node whose radio sends the command: checks that NODE's recorded admin "
        "keys include its key. --transmit connects to it, and refuses another one."
    ),
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Estimate only. Nothing is opened and nothing is sent.",
)
@click.option(
    "--transmit",
    is_flag=True,
    default=False,
    help="Send the command over the radio, once, and wait for the reply. Only ver and help.",
)
@_json_option
@transport_options
@pass_cli
@handle_cli_errors
def dm_ask(
    ctx: CliContext,
    *,
    node_id: NodeId,
    command: str,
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
    """Estimate what asking NODE a command would cost, or send it.

    COMMAND is ver, help, ota or directs. Works out from the template, the
    database, the local health history and the airtime journal whether the
    command would be allowed and what it would cost each relay on the way,
    which are often other people's nodes: over all commands of an hour, at
    most 36 s of airtime (a policy of this tool, not a legal limit). The
    figures are a planning estimate, not a measurement.

    --dry-run stops there. --transmit puts real packets on a radio channel
    you share with others: it connects to the gateway, normally with --host,
    checks it, sends the command once, and stores and prints the reply.
    Connecting over TCP may disconnect another program, such as the phone
    app, from the gateway.

    Exit code 5 when a rule refuses the command, or no reply came.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node to ask.
        command: The command.
        gateway: The node whose radio sends it, from ``--gateway``.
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
        SettingsError: Without exactly one of ``--dry-run`` and ``--transmit``,
            or with ``--transmit`` for a command it does not send yet or on a
            system without file locks (exit code 2), before anything is read.
        ConnectionFailedError: If the gateway cannot be reached, or the
            connection fails while the command is sent (exit code 5).
        CacheError: If the reply cannot be stored; it is printed first (exit
            code 3).
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP (exit code 130).
        SystemExit: With exit code 5 when a rule refuses the command, or no
            reply came.
    """
    asked = DmCommand(command)
    _require_mode(asked, dry_run=dry_run, transmit=transmit)
    lora = ctx.load_template().lora
    with ctx.open_database() as db:
        record = db.nodes.find(node_id)
        gateway_record = db.nodes.find(gateway)
        public_keys = db.keys.public_key_map()
    cache_dir = ctx.trusted_cache_dir(create=False)
    now = time.time()
    reading = air_util_tx(HistoryStore(cache_dir / HISTORY_DIRNAME).load(node_id), now=now)
    inputs = DmInputs(
        destination=destination_facts(node_id, record, public_keys, reading),
        gateway=gateway_facts(gateway, gateway_record, public_keys),
        region=lora.region,
        preset=lora.modem_preset if lora.use_preset else None,
        hop_limit=lora.hop_limit,
        override_duty_cycle=lora.override_duty_cycle,
        command=asked,
        build_env="" if record is None else record.build_env,
        journal=read_journal(cache_dir),
        now=now,
    )
    plan = plan_dm(inputs)
    if transmit and not plan.refusals and record is not None and gateway_record is not None:
        transmit_command(
            ctx,
            AskRequest(
                inputs=inputs,
                gateway=Peer(gateway, public_keys[gateway_record.public_key_ref]),
                target=Peer(node_id, public_keys[record.public_key_ref]),
            ),
            TransportOptions(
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
        return
    if json_output:
        echo_json(not_sent_json(plan) if transmit else dm_plan_to_json(plan))
    else:
        heading = f"{plan.text} to {plan.destination} was not sent, and nothing was opened."
        ctx.print_out(render_dm_text(plan, heading=heading if transmit else None))
    if plan.refusals:
        raise SystemExit(int(ExitCode.PROVISIONING))

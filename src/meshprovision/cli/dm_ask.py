"""``mesh dm ask`` -- plan one admin command to a node, and with ``--transmit`` send it.

The plan is offline: the template, the database, the local health history and the airtime
journal. ``--dry-run`` prints it and stops there. ``--transmit`` applies the same rules
first; only a command none of them refuses goes on to :mod:`meshprovision.cli.dm_transmit`,
the one module that connects and sends. :func:`run_command` does the same for ``mesh dm
seed``, ``seed-stop`` and ``install``. This module names no send API and opens no connection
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
from meshprovision.cli.db_discard import discard_extra_content_option
from meshprovision.cli.dm import _CommandType, _require_record_use
from meshprovision.cli.dm_inputs import Asking, command_inputs
from meshprovision.cli.dm_next import Asked, next_after_dry_run
from meshprovision.cli.dm_options import json_option, yes_option
from meshprovision.cli.dm_record import RecordMode, record_mode, record_option
from meshprovision.cli.dm_seed_confirm import confirm_install, confirm_seed
from meshprovision.cli.dm_transmit import (
    AskRequest,
    not_sent_json,
    transmit_command,
)
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.known_nodes import print_missing_nodes
from meshprovision.cli.transport import TransportOptions, transport_options
from meshprovision.db.locking import is_lock_available
from meshprovision.dm.ask import Peer
from meshprovision.dm.parse import DmCommand
from meshprovision.errors import ExitCode, SettingsError
from meshprovision.learn.journal import database_name, read_entries
from meshprovision.provisioning.connection import Transport
from meshprovision.remote.dm_plan import plan_dm
from meshprovision.remote.dm_render import dm_plan_to_json, render_dm_text

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.nodeid import NodeId

__all__ = [
    "dm_ask",
    "dry_run_option",
    "gateway_option",
    "require_mode",
    "run_command",
    "transmit_option",
]

_ASKABLE: Final[tuple[DmCommand, ...]] = (
    DmCommand.VER,
    DmCommand.HELP,
    DmCommand.OTA,
    DmCommand.DIRECTS,
)
"""The commands offered, all of which change nothing. Named one by one, so that a command added
to ``DmCommand`` to read its replies cannot be sent by that alone."""

gateway_option = click.option(
    "--gateway",
    callback=node_id_callback,
    required=True,
    metavar="NODE",
    help=(
        "The database node whose radio sends the command: checks that NODE's recorded admin "
        "keys include its key. --transmit connects to it, and refuses another one."
    ),
)
dry_run_option = click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Estimate only. Nothing is opened and nothing is sent.",
)
transmit_option = click.option(
    "--transmit",
    is_flag=True,
    default=False,
    help="Send the command over the radio, once, and wait for the reply.",
)


def require_mode(*, dry_run: bool, transmit: bool, command: str = "ask") -> None:
    """Refuse anything but one of the two modes, and sending where it is not safe.

    Args:
        dry_run: Whether ``--dry-run`` is given.
        transmit: Whether ``--transmit`` is given.
        command: The ``mesh dm`` command, for the message.

    Raises:
        SettingsError: If neither or both are given, or for ``--transmit`` where two runs
            cannot be kept from charging the airtime journal at the same time.
    """
    if dry_run and transmit:
        raise SettingsError("Give --dry-run or --transmit, not both.")
    if not dry_run and not transmit:
        raise SettingsError(
            f"mesh dm {command} needs --dry-run or --transmit.",
            hint="--dry-run prints an estimate; --transmit sends the command over the radio.",
        )
    if transmit and not is_lock_available():
        raise SettingsError(
            "--transmit is not available on this system: it has no file locks (POSIX fcntl), "
            "so two runs at once could each send a command the airtime rules allow only once.",
            hint="Use --dry-run for the estimate, and send the command from the phone app.",
        )


@click.command(
    name="ask",
    cls=MeshCommand,
    epilog=examples(
        "mesh dm ask deadbe01 ver --gateway deadbe0a --dry-run",
        "mesh dm ask deadbe01 ver --gateway deadbe0a --host 192.0.2.10 --transmit",
        "mesh dm ask deadbe01 ota --gateway deadbe0a --host 192.0.2.10 --transmit",
    ),
    context_settings=CONTEXT_SETTINGS,
)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@click.argument(
    "command", metavar="COMMAND", type=_CommandType(list(_ASKABLE), case_sensitive=False)
)
@gateway_option
@dry_run_option
@transmit_option
@record_option
@yes_option
@discard_extra_content_option
@json_option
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
    record: bool | None,
    yes: bool,
    discard_extra_content: bool,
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
    app, from the gateway. What a ver reply states about the firmware, or an
    ota reply about an installed image, then updates NODE's database row,
    unless --no-record is given.

    Exit code 5 when a rule refuses the command, or no reply came.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node to ask.
        command: The command.
        gateway: The node whose radio sends it, from ``--gateway``.
        dry_run: Estimate only, from ``--dry-run``.
        transmit: Send it, from ``--transmit``.
        record: Whether to write what the reply states to the database, from
            ``--record``/``--no-record``; ``None`` to go by the setting.
        yes: Ignored, from ``-y``/``--yes``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        json_output: Whether to emit JSON, from ``--json``.
        port: Serial port, from ``--port``.
        ble_address: BLE address, from ``--ble-address``.
        ble_scan: Whether to scan for BLE devices, from ``--ble-scan``.
        host: TCP host, from ``--host``.
        interface: The transport to force, from ``--interface``.
        timeout: Connect timeout in seconds, from ``--timeout``.
        ble_scan_timeout: BLE scan duration, from ``--ble-scan-timeout``.

    Raises:
        click.UsageError: If ``--record`` is given without ``--transmit`` or
            for another command than ver or ota, or ``--discard-extra-content``
            for another command or when nothing is recorded.
        SettingsError: Without exactly one of ``--dry-run`` and ``--transmit``,
            or with ``--transmit`` on a system without file locks (exit code 2),
            before anything is read.
        ConnectionFailedError: If the gateway cannot be reached, or the
            connection fails while the command is sent (exit code 5).
        CacheError: If the reply cannot be stored; it is printed first (exit
            code 3).
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP (exit code 130).
        SystemExit: With exit code 5 when a rule refuses the command, or no
            reply came.
    """
    asked = DmCommand(command)
    require_mode(dry_run=dry_run, transmit=transmit)
    del yes
    _require_record_use(asked, record, discard_extra_content=discard_extra_content)
    if record and not transmit:
        raise click.UsageError("--record needs --transmit: without it there is no reply.")
    mode = record_mode(ctx, record, discard_extra_content=discard_extra_content)
    run_command(
        ctx,
        asked,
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
        record=mode,
    )


def run_command(
    ctx: CliContext,
    command: DmCommand,
    *,
    node_id: NodeId,
    gateway: NodeId,
    transmit: bool,
    options: TransportOptions,
    json_output: bool,
    record: RecordMode | None = None,
    seed_target: NodeId | None = None,
) -> None:
    """Plan a command and print the plan, or send it when nothing refuses it.

    Shared with ``mesh dm seed``, ``seed-stop`` and ``install``. A ``seed`` or ``install``
    that would be sent is always confirmed here first
    (:mod:`~meshprovision.cli.dm_seed_confirm`).

    Args:
        ctx: The shared CLI context.
        command: The command.
        node_id: The node it is for.
        gateway: The node whose radio sends it.
        transmit: Send it, instead of printing the plan only.
        options: How to reach the gateway.
        json_output: Whether to emit JSON.
        record: How to write what the reply states to the database; ``None`` for a command
            whose reply states nothing for it.
        seed_target: For ``seed``, the node that is to receive the image.

    Raises:
        SystemExit: With exit code 5 when a rule refuses the command, or no reply came.
    """
    lora = ctx.load_template().lora
    with ctx.open_database() as db:
        target_record = db.nodes.find(node_id)
        gateway_record = db.nodes.find(gateway)
        receiver = None if seed_target is None else db.nodes.find(seed_target)
        public_keys = db.keys.public_key_map()
        rows = tuple(db.nodes.all())
    cache_dir = ctx.trusted_cache_dir(create=False)
    inputs = command_inputs(
        cache_dir,
        lora,
        Asking(command, node_id, target_record, seed_target, receiver),
        gateway=gateway,
        gateway_record=gateway_record,
        public_keys=public_keys,
        learned=read_entries(cache_dir, database_name(ctx.settings.db_path)),
        now=time.time(),
    )
    plan = plan_dm(inputs)
    if transmit and not plan.refusals and target_record is not None and gateway_record is not None:
        if command is DmCommand.SEED:
            confirm_seed(
                ctx,
                plan,
                node_name=target_record.short_name,
                target_name="" if receiver is None else receiver.short_name,
            )
        elif command is DmCommand.INSTALL:
            confirm_install(
                ctx,
                inputs,
                plan,
                node_name=target_record.short_name,
                gateway_name=gateway_record.short_name,
            )
        transmit_command(
            ctx,
            AskRequest(
                inputs=inputs,
                gateway=Peer(gateway, public_keys[gateway_record.public_key_ref]),
                target=Peer(node_id, public_keys[target_record.public_key_ref]),
            ),
            options,
            json_output=json_output,
            record=record,
            asked=Asked(
                node_id,
                gateway,
                {
                    "firmware_version": target_record.firmware_version,
                    "build_env": target_record.build_env,
                    "bootloader_version": target_record.bootloader_version,
                },
            ),
        )
        return
    if json_output:
        echo_json(not_sent_json(plan) if transmit else dm_plan_to_json(plan))
    else:
        heading = f"{plan.text} to {plan.destination} was not sent, and nothing was opened."
        ctx.print_out(render_dm_text(plan, heading=heading if transmit else None))
    if plan.refusals:
        if not json_output:
            named = (node_id, gateway, *(() if seed_target is None else (seed_target,)))
            print_missing_nodes(ctx, named, rows)
        raise SystemExit(int(ExitCode.PROVISIONING))
    next_after_dry_run(ctx, plan, json_output=json_output)

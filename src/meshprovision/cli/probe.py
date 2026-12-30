"""``mesh probe`` -- ask a node over the radio who and where it is and how it does.

The plan is offline, as for ``mesh dm ask``: the template, the database, the local health
history and the airtime journal. It is printed and that is all, unless ``--transmit`` is given;
then a probe no rule refuses goes on to :mod:`meshprovision.cli.probe_transmit`, which connects
and sends. This module names no send API and opens no connection, and the database is only
read (``tests/unit/test_readonly_probe_boundary.py``).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    node_id_callback,
    pass_cli,
)
from meshprovision.cli.dm import _json_option, _yes_option
from meshprovision.cli.dm_ask import require_mode
from meshprovision.cli.dm_inputs import Asking, command_inputs
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.known_nodes import print_missing_nodes
from meshprovision.cli.next_steps import command_again, print_next, reach_options, typed_node
from meshprovision.cli.probe_output import key_warning, print_result, result_json
from meshprovision.cli.probe_transmit import ProbeRequest, ProbeRun, transmit_probe
from meshprovision.cli.recording import row_name
from meshprovision.cli.transport import TransportOptions, transport_options
from meshprovision.dm.ask import Peer
from meshprovision.dm.parse import DmCommand
from meshprovision.errors import ExitCode, NodeNotFoundError
from meshprovision.hints_dm import Route, after_dm_dry_run, after_probe
from meshprovision.learn.journal import database_name, read_entries
from meshprovision.lora_ota import LoraOta
from meshprovision.node_match import missing_node_hint
from meshprovision.probe.compare import differences
from meshprovision.provisioning.connection import Transport
from meshprovision.remote.dm_plan import DmInputs
from meshprovision.remote.probe_plan import ProbeKind, ProbePlan, plan_probe
from meshprovision.remote.probe_render import probe_plan_to_json, render_probe_text

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.nodeid import NodeId

__all__ = ["probe"]

_MAX_WAIT_SECONDS: Final[int] = 600


@dataclass(frozen=True, slots=True)
class _Book:
    """What of the database a probe goes by.

    Attributes:
        node: The row of the node to ask.
        gateway: The row of the gateway, ``None`` without one.
        rows: Every row, to name what a mistyped id may mean.
        keys: The recorded public keys, by ref.
    """

    node: NodeRecord
    gateway: NodeRecord | None
    rows: tuple[NodeRecord, ...]
    keys: dict[str, bytes]


def _read_book(ctx: CliContext, node: NodeId, gateway: NodeId) -> _Book:
    """Read the rows, for reading only.

    Raises:
        NodeNotFoundError: If the node to ask has no row.
    """
    with ctx.open_database() as db:
        rows = tuple(db.nodes.all())
        record = db.nodes.find(node)
        if record is None:
            raise NodeNotFoundError(
                f"{node.display} is not in the database; mesh only asks nodes that are.",
                node_id=node.display,
                source="database",
                hint=missing_node_hint(node, rows),
            )
        return _Book(record, db.nodes.find(gateway), rows, dict(db.keys.public_key_map()))


@click.command(
    name="probe",
    cls=MeshCommand,
    epilog=examples(
        "mesh probe deadbe01 --gateway deadbe0a",
        "mesh probe deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit",
        "mesh probe deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit --trace",
    ),
    context_settings=CONTEXT_SETTINGS,
)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@click.option(
    "--gateway",
    callback=node_id_callback,
    required=True,
    metavar="NODE",
    help=(
        "The database node whose radio asks. --transmit connects to it, and refuses another one."
    ),
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Show what would be sent and what it costs, and send nothing. This is the default.",
)
@click.option(
    "--transmit",
    is_flag=True,
    default=False,
    help="Send the requests over the radio, each once, and wait for the answers.",
)
@click.option("--no-position", is_flag=True, default=False, help="Do not ask for the position.")
@click.option(
    "--no-telemetry", is_flag=True, default=False, help="Do not ask for battery and load."
)
@click.option("--trace", is_flag=True, default=False, help="Ask for the route to NODE too.")
@click.option(
    "--ver/--no-ver",
    "version",
    default=None,
    help=(
        "Whether to ask !ver too, for the firmware version. By default only a node whose recorded "
        "build has LoRaOTA is asked."
    ),
)
@click.option(
    "--wait",
    type=click.IntRange(1, _MAX_WAIT_SECONDS),
    default=None,
    metavar="SECONDS",
    help="Wait this long for each answer at most, instead of the estimate's longest deadline.",
)
@click.option(
    "--record/--no-record",
    "record",
    default=None,
    help="Has no effect yet: a probe never writes to the database.",
)
@_yes_option
@_json_option
@transport_options
@pass_cli
@handle_cli_errors
def probe(
    ctx: CliContext,
    *,
    node_id: NodeId,
    gateway: NodeId,
    dry_run: bool,
    transmit: bool,
    no_position: bool,
    no_telemetry: bool,
    trace: bool,
    version: bool | None,
    wait: int | None,
    record: bool | None,
    yes: bool,
    json_output: bool,
    port: str | None,
    ble_address: str | None,
    ble_scan: bool,
    host: str | None,
    interface: str | None,
    timeout: int,
    ble_scan_timeout: float,
) -> None:
    """Ask NODE over the radio for its names, position and battery.

    Without --transmit it only shows the requests and what they would cost each
    relay on the way, by the rules of mesh dm ask: all commands of an hour take
    at most 36 s of airtime (a policy of this tool, not a legal limit).

    --transmit puts real packets on a radio channel you share with others: it
    connects to the gateway, normally with --host, checks it, and asks for node
    info, position and telemetry, one packet each, one after the other. Any
    Meshtastic node may answer; it need not have your admin key. Connecting over
    TCP may disconnect another program, such as the phone app, from the gateway.

    Shows the answers and what differs from the database, which is not changed.
    Settings are neither read nor changed.

    Exit code 5 when a rule refuses the probe or nothing was answered, 6 when an
    answer came with another key than the recorded one, 3 when NODE is not in
    the database.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node to ask.
        gateway: The node whose radio asks, from ``--gateway``.
        dry_run: Send nothing, from ``--dry-run``; so it is without ``--transmit`` too.
        transmit: Send the requests, from ``--transmit``.
        no_position: Leave the position out, from ``--no-position``.
        no_telemetry: Leave the metrics out, from ``--no-telemetry``.
        trace: Ask for the route too, from ``--trace``.
        version: Whether to ask ``!ver``, from ``--ver``/``--no-ver``; ``None`` to go by the
            recorded build.
        wait: The longest wait for each answer in seconds, from ``--wait``.
        record: Ignored, from ``--record``/``--no-record``.
        yes: Ignored, from ``-y``/``--yes``.
        json_output: Whether to emit JSON, from ``--json``.
        port: Serial port, from ``--port``.
        ble_address: BLE address, from ``--ble-address``.
        ble_scan: Whether to scan for BLE devices, from ``--ble-scan``.
        host: TCP host, from ``--host``.
        interface: The transport to force, from ``--interface``.
        timeout: Connect timeout in seconds, from ``--timeout``.
        ble_scan_timeout: BLE scan duration, from ``--ble-scan-timeout``.

    Raises:
        SettingsError: With both ``--dry-run`` and ``--transmit``, or with ``--transmit`` on a
            system without file locks (exit code 2), before anything is read.
        NodeNotFoundError: If NODE is not in the database (exit code 3).
        ConnectionFailedError: If the gateway cannot be reached, or the connection fails
            before anything was sent (exit code 5).
        CacheError: If the answer to ``!ver`` cannot be stored; it is printed first (exit
            code 3).
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP (exit code 130).
        SystemExit: With exit code 5 or 6, as above.
    """
    require_mode(dry_run=dry_run or not transmit, transmit=transmit, command="probe")
    del record, yes
    book = _read_book(ctx, node_id, gateway)
    left_out = {
        ProbeKind.POSITION: no_position,
        ProbeKind.TELEMETRY: no_telemetry,
        ProbeKind.TRACE: not trace,
        ProbeKind.VERSION: True,  # decided by the plan
    }
    kinds = tuple(kind for kind in ProbeKind if not left_out.get(kind, False))
    inputs = _inputs(ctx, book, node_id, gateway)
    plan = plan_probe(inputs, kinds, version=version)
    if transmit and not plan.refusals and book.gateway is not None:
        request = ProbeRequest(
            inputs=inputs,
            kinds=kinds,
            version=version,
            gateway=Peer(gateway, book.keys[book.gateway.public_key_ref]),
            target=Peer(node_id, book.keys.get(book.node.public_key_ref, b"")),
            wait=wait,
        )
        options = TransportOptions(
            interface=Transport(interface) if interface is not None else None,
            port=port,
            ble_address=ble_address,
            ble_scan=ble_scan,
            host=host,
            timeout=timeout,
            ble_scan_timeout=ble_scan_timeout,
        )
        _report(ctx, transmit_probe(ctx, request, options), book, json_output=json_output)
        return
    _report_plan(ctx, plan, transmit=transmit, json_output=json_output)
    if plan.refusals:
        if not json_output:
            print_missing_nodes(ctx, (gateway,), book.rows)
        raise SystemExit(int(ExitCode.PROVISIONING))
    hints = after_dm_dry_run(
        command_again("--transmit"), types_name_of="", has_reach=bool(reach_options())
    )
    print_next(ctx, hints, json_output=json_output)


def _inputs(ctx: CliContext, book: _Book, node: NodeId, gateway: NodeId) -> DmInputs:
    cache_dir = ctx.trusted_cache_dir(create=False)
    return command_inputs(
        cache_dir,
        ctx.load_template().lora,
        Asking(DmCommand.VER, node, book.node),
        gateway=gateway,
        gateway_record=book.gateway,
        public_keys=book.keys,
        learned=read_entries(cache_dir, database_name(ctx.settings.db_path)),
        now=time.time(),
    )


def _report_plan(ctx: CliContext, plan: ProbePlan, *, transmit: bool, json_output: bool) -> None:
    """Print a plan that was not sent."""
    if json_output:
        echo_json(result_json(plan, None) if transmit else probe_plan_to_json(plan))
        return
    heading = f"The probe of {plan.destination} was not sent, and nothing was charged."
    ctx.print_out(render_probe_text(plan, heading=heading if transmit else None))


def _report(ctx: CliContext, run: ProbeRun, book: _Book, *, json_output: bool) -> None:
    """Print what came of a probe that connected, and end with its exit code.

    Raises:
        CacheError: If the answer to ``!ver`` could not be stored, once it is printed.
        SystemExit: With exit code 5 when it was refused or nothing was answered, 6 when an
            answer came with another key than the recorded one.
    """
    plan, result, target = run.plan, run.result, run.request.target
    if plan is None or result is None:
        if plan is not None:
            _report_plan(ctx, plan, transmit=True, json_output=json_output)
        is_conflict = run.has_other_key_at_gateway
        raise SystemExit(int(ExitCode.CRYPTO if is_conflict else ExitCode.PROVISIONING))
    differs = differences(result, book.node)
    if json_output:
        reply_id = None if run.stored is None else run.stored.id
        echo_json(result_json(plan, result, differs, reply_id=reply_id))
    else:
        print_result(ctx, row_name(book.node), result, differs)
    if result.ignored:
        counts = ", ".join(f"{count} {reason}" for reason, count in result.ignored.items())
        ctx.warn(f"Ignored packet(s): {counts}.")
    if result.other_key:
        ctx.warn(key_warning(target.node, target.key, result.other_key))
    if not json_output:
        ctx.require_report_written()
    if run.failure is not None:
        raise run.failure
    hints = after_probe(
        typed_node(target.node),
        Route(typed_node(run.request.gateway.node), reach_options()),
        command_again(),
        has_other_key=bool(result.other_key),
        has_answer=result.has_answer,
        has_version=run.stored is not None and any(d.kind is ProbeKind.VERSION for d in differs),
        lora_ota=book.node.lora_ota in (LoraOta.NODE, LoraOta.HUB),
    )
    print_next(ctx, hints, json_output=json_output)
    if result.other_key:
        raise SystemExit(int(ExitCode.CRYPTO))
    if not result.has_answer:
        raise SystemExit(int(ExitCode.PROVISIONING))

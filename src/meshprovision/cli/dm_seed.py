"""``mesh dm seed``, ``seed-stop`` and ``seed-status`` -- send a firmware image on by LoRa.

``seed`` asks a node to send the image it holds to a direct neighbour, and ``seed-stop`` to
end that. They are planned, charged and sent as ``mesh dm ask`` sends a question
(:func:`meshprovision.cli.dm_ask.run_command`), and are the only commands of ``mesh dm`` that
change what a node does. ``seed-status`` reads the notes and replies mesh stored; it is
offline. This module names no send API and opens no connection
(``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    node_id_callback,
    pass_cli,
)
from meshprovision.cli.dm import _print_parts, _reply_json
from meshprovision.cli.dm_ask import (
    dry_run_option,
    gateway_option,
    require_mode,
    run_command,
    transmit_option,
)
from meshprovision.cli.dm_options import json_option
from meshprovision.cli.dm_progress import ask_ota, estimate_json, warn_of_future
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.next_steps import print_next
from meshprovision.cli.transport import TransportOptions, transport_options
from meshprovision.dm.estimate import estimate_text
from meshprovision.dm.installs import is_installed
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.progress import future_dated, transfer_of
from meshprovision.dm.seed_lines import SeedState
from meshprovision.dm.seeds import SEEDS_FILENAME, last_ota_reply, read_seeds, with_finishes
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import CacheError
from meshprovision.hints_dm import after_seed_status, airtime_text
from meshprovision.nodeid import NodeId
from meshprovision.provisioning.connection import Transport

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.dm.progress import Sending
    from meshprovision.dm.store import StoredReply
    from meshprovision.remote.plan_types import SeedNote

__all__ = ["dm_seed", "dm_seed_status", "dm_seed_stop"]

_TIME: Final[str] = "%Y-%m-%d %H:%M:%S"


@click.command(
    name="seed",
    cls=MeshCommand,
    epilog=examples(
        "mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --dry-run",
        "mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --host 192.0.2.10 \\",
        "    --transmit",
    ),
    context_settings=CONTEXT_SETTINGS,
)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@click.argument("target", metavar="TARGET", callback=node_id_callback)
@gateway_option
@dry_run_option
@transmit_option
@json_option
@transport_options
@pass_cli
@handle_cli_errors
def dm_seed(
    ctx: CliContext,
    *,
    node_id: NodeId,
    target: NodeId,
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
    """Make NODE send the firmware image it holds to TARGET, for hours to days.

    It goes by LoRa: NODE then transmits 2 % of the time (72 s per hour) on a channel you
    share with others, twice what mesh allows its own commands, until TARGET
    has the whole image or you run mesh dm seed-stop. TARGET must be a
    direct neighbour of NODE and run the same build. It installs nothing.
    mesh warns when that image is older than what TARGET runs.

    --dry-run says whether the command would be allowed. --transmit first
    asks you to type TARGET's short name, at a terminal: no option answers
    that. Then it sends the command once over the radio, as mesh dm ask does.

    Exit code 5 when a rule refuses the command, there is no terminal, or no
    reply came.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node that is to send the image it holds.
        target: The node that is to receive it.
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
        click.Abort: If the name typed is not TARGET's (exit code 130).
        ConnectionFailedError: As ``mesh dm ask`` (exit code 5).
        CacheError: If the reply cannot be stored; it is printed first (exit
            code 3).
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP (exit code 130).
        SystemExit: With exit code 5 when a rule refuses the command, or no
            reply came.
    """
    require_mode(dry_run=dry_run, transmit=transmit, command="seed")
    run_command(
        ctx,
        DmCommand.SEED,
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
        seed_target=target,
    )


@click.command(
    name="seed-stop",
    cls=MeshCommand,
    epilog=examples(
        "mesh dm seed-stop deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit",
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
def dm_seed_stop(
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
    """Make NODE stop sending the firmware image it holds.

    Sends one command over the radio, as mesh dm ask does, and asks nothing first. Once
    NODE answers OK seed stopped, or NO seed running, mesh counts no transfer of it as
    running, and another mesh dm seed is possible. Neither the hour's airtime budget nor
    a busy NODE holds it back, but the 60 s after the last command to NODE
    do.

    Exit code 5 when a rule refuses the command, or no reply came.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node that is to stop.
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
        ConnectionFailedError: As ``mesh dm ask`` (exit code 5).
        CacheError: If the reply cannot be stored; it is printed first (exit
            code 3).
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP (exit code 130).
        SystemExit: With exit code 5 when a rule refuses the command, or no
            reply came.
    """
    require_mode(dry_run=dry_run, transmit=transmit, command="seed-stop")
    run_command(
        ctx,
        DmCommand.SEED_STOP,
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


@click.command(name="seed-status", cls=MeshCommand, context_settings=CONTEXT_SETTINGS)
@json_option
@pass_cli
@handle_cli_errors
def dm_seed_status(ctx: CliContext, *, json_output: bool) -> None:
    """Show which node was asked to send an image to which, and since when.

    With the last stored reply of each to !ota. Reads only the cache
    directory and asks no node: it shows what mesh dm seed noted, not what a
    node does now, and nothing of a transfer started from the phone app.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        CacheError: If the notes cannot be read (exit code 3).
    """
    cache_dir = ctx.trusted_cache_dir(create=False)
    notes = read_seeds(cache_dir)
    if notes is None:
        raise CacheError(
            "The notes of transfers cannot be read, so whether one is running is unknown.",
            path=str(cache_dir / SEEDS_FILENAME),
            hint=f"Delete {cache_dir / SEEDS_FILENAME} if you know that none is.",
        )
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    ended, now = with_finishes(cache_dir, notes), time.time()
    transfers = [transfer_of(cache_dir, note, now=now) for note in ended]
    nodes = [label for note in ended for label in (note.node, note.target)]
    warn_of_future(ctx, future_dated(cache_dir, nodes, now=now))
    rows = [
        (
            note,
            last_ota_reply(store, NodeId.from_hex(note.node.removeprefix("!"))),
            transfer.sender,
        )
        for note, transfer in zip(ended, transfers, strict=True)
    ]
    if json_output:
        echo_json({"seeds": [_seed_json(*row) for row in rows]})
        return
    if not rows:
        ctx.info("No transfer was started with `mesh dm seed`, or each was stopped.")
    for row in rows:
        _print_seed(ctx, *row)
    ctx.require_report_written()
    active = [n for n, *_ in rows if n.finished_at is None]
    running = [(n.node, n.target) for n in active if n.state != SeedState.BUSY]
    busy = [n.node.removeprefix("!") for n in active if n.state == SeedState.BUSY]
    pairs = [(node.removeprefix("!"), target.removeprefix("!")) for node, target in running]
    over = [
        target.hex
        for n, *_ in rows
        if n.received
        and n.finished_at is not None
        and not is_installed(
            cache_dir, target := NodeId.parse(n.target), n.version, since=n.finished_at
        )
    ]
    print_next(ctx, after_seed_status(pairs, over, busy))


def _utc(time: float) -> datetime:
    return datetime.fromtimestamp(time, tz=UTC)


def _print_seed(
    ctx: CliContext, note: SeedNote, last: StoredReply | None, sender: Sending | None
) -> None:
    """Print one transfer and the last thing its sender said about it."""
    if note.finished_at is not None:
        ended = "finished: verified" if note.received else f"over, not finished: {note.state}"
        state = f"{ended} in the reply stored {_utc(note.finished_at):{_TIME}} UTC"
    elif note.state == SeedState.BUSY:
        state = (
            f"{note.node} answered that it was busy, so another transfer may be running; not known "
            "to be over"
        )
    elif note.confirmed:
        state = f"{note.node} answered that it sends; not known to be over"
    else:
        state = f"{note.node} did not confirm it; not known to be over"
    ctx.info(
        f"{note.node} -> {note.target}, asked {_utc(note.asked_at):{_TIME}} UTC with "
        f"{note.version or 'no version'} recorded; {state}"
    )
    if last is None:
        ctx.info(f"  No !ota reply of {note.node} is stored.")
        return
    older = last.stored_at.timestamp() <= note.asked_at
    ctx.info(
        f"  last !ota reply, stored {last.stored_at:{_TIME}} UTC"
        f"{', from before this transfer' if older else ''}:"
    )
    _print_parts(ctx, last.parts)
    share = airtime_text(parse_reply(last.command, last.parts).fields)
    if share and not older and note.finished_at is None:
        ctx.info(f"  {share}")
    if sender is None or sender.estimate is None or note.finished_at is not None:
        return
    age = max(0.0, time.time() - sender.at)
    if text := estimate_text(sender.estimate, age=age, ask=ask_ota(note.node)):
        ctx.info(f"  {text}")


def _seed_json(
    note: SeedNote, last: StoredReply | None, sender: Sending | None
) -> dict[str, object]:
    """Render one transfer for ``--json``."""
    finished = note.finished_at
    return {
        "node_id": note.node.removeprefix("!"),
        "target_id": note.target.removeprefix("!"),
        "asked_at": _utc(note.asked_at).isoformat(),
        "version": note.version,
        "confirmed": note.confirmed,
        "finished_at": None if finished is None else _utc(finished).isoformat(),
        "state": None if finished is None else note.state or "verified",
        "last_ota": None if last is None else _reply_json(last),
        "estimate": None if sender is None else estimate_json(sender.estimate),
    }

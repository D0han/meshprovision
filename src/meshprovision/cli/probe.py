"""``mesh probe`` -- ask nodes over the radio who and where they are and how they do.

The plan is offline, as for ``mesh dm ask``: the template, the database, the local health
history and the airtime journal. It is printed and that is all, unless ``--transmit`` is given;
then a probe no rule refuses goes on to :mod:`meshprovision.cli.probe_transmit`, which connects
and sends. Then :mod:`meshprovision.cli.probe_report` prints the answers and has them written to
the nodes' rows. This module names no send API, opens no connection and only reads the database
(``tests/unit/test_readonly_probe_boundary.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

from meshprovision.cli.common import CONTEXT_SETTINGS, handle_cli_errors, pass_cli
from meshprovision.cli.dm_ask import require_mode
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.known_nodes import print_missing_nodes
from meshprovision.cli.next_steps import command_again, print_next
from meshprovision.cli.probe_options import ProbeOptions, probe_options, resolve_reach
from meshprovision.cli.probe_report import Report, report_group_plan, report_plan
from meshprovision.cli.probe_select import plan_nodes, read_book
from meshprovision.cli.probe_transmit import transmit_probe
from meshprovision.errors import ExitCode
from meshprovision.hints_dm import after_dm_dry_run

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext

__all__ = ["probe"]


@click.command(
    name="probe",
    cls=MeshCommand,
    epilog=examples(
        "mesh probe deadbe01 --gateway deadbe0a",
        "mesh probe deadbe01 --gateway deadbe0a --host 192.0.2.10 --transmit",
        "mesh probe deadbe01 deadbe02 --gateway deadbe0a --host 192.0.2.10 --transmit",
        "mesh probe --fleet town --gateway deadbe0a",
    ),
    context_settings=CONTEXT_SETTINGS,
)
@probe_options
@pass_cli
@handle_cli_errors
def probe(ctx: CliContext, options: ProbeOptions) -> None:
    """Ask NODE over the radio who and where it is, and update its database row.

    Without --transmit it only shows the requests and what they would cost each
    relay on the way, by the rules of mesh dm ask: all commands of an hour take
    at most 36 s of airtime (a policy of this tool, not a legal limit).

    --transmit puts real packets on a radio channel you share with others: it
    connects to the gateway, normally with --host, checks it, and asks for node
    info, position and telemetry, one packet each, one after the other. Any
    Meshtastic node may answer; it need not have your admin key. Connecting over
    TCP may disconnect another program, such as the phone app, from the gateway.

    Then it writes to NODE's database row what the answers say: names, hardware
    model, role, position, and with !ver the firmware version, build and
    bootloader version. They replace what you typed there; each change is
    listed. --no-record only shows them. NODE's settings are not changed.

    Several NODEs, or those of a --fleet, are asked one after the other over one
    connection, 30 s apart. If one may not be asked, or all of them together
    cost more than an hour's share has left, nothing is sent. With --ver, a node
    that cannot answer !ver is asked for the rest, and a note says why. A node
    answers node info once in 12 hours; until then it is asked for the rest only.

    Exit code 5 when a rule refuses the probe, nothing was answered, or an answer
    has a key that contradicts the database or the gateway (KEY CONFLICT), 3 when
    NODE is not in the database. With several nodes, the highest code of them.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        options: What was typed.

    Raises:
        SettingsError: With both ``--dry-run`` and ``--transmit``, with ``--transmit`` on a
            system without file locks, without a node or a gateway, or with too many nodes
            (exit code 2), before anything is sent.
        NodeNotFoundError: If a NODE is not in the database (exit code 3).
        ConnectionFailedError: If the gateway cannot be reached, or the connection fails
            before anything was sent (exit code 5).
        CacheError: If the answer to ``!ver`` cannot be stored; it is printed first (exit
            code 3).
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP (exit code 130).
        SystemExit: With exit code 5, as above.
    """
    transmit, is_json = options.transmit, options.json_output
    require_mode(dry_run=options.dry_run or not transmit, transmit=transmit, command="probe")
    for node, count in options.repeated:
        times = "twice" if count == 2 else f"{count} times"  # English
        ctx.info(f"{node.display} is listed {times}, asked once.")
    reach = resolve_reach(ctx, options)
    book = read_book(ctx, options, reach.gateway)
    planned, group = plan_nodes(ctx, book, options, reach.gateway)
    is_refused = bool(planned[0].plan.refusals) if options.is_single else group.is_refused
    if transmit and not is_refused:
        report = Report(ctx, book, planned, group, options, reach)
        requests = [one.request(book, options, reach.gateway) for one in planned]
        if group.longest_seconds and not options.is_single:
            minutes = max(1, round(group.longest_seconds / 60))
            ctx.info(f"Asking {len(planned)} node(s), for {minutes} min at most.")
        run = transmit_probe(ctx, requests, reach.transport, on_interrupt=report.interrupted)
        report.finish(run)
        return
    if options.is_single:
        report_plan(ctx, planned[0].plan, transmit=transmit, json_output=is_json)
    else:
        report_group_plan(ctx, group, transmit=transmit, json_output=is_json)
    if is_refused:
        if not is_json:
            print_missing_nodes(ctx, (reach.gateway,), book.rows)
        raise SystemExit(int(ExitCode.PROVISIONING))
    again = command_again("--transmit")
    hints = after_dm_dry_run(again, types_name_of="", has_reach=bool(reach.words))
    print_next(ctx, hints, json_output=is_json)

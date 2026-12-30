"""``mesh dm progress`` -- how far a firmware transfer is, and how long it still takes.

Offline: it reads the stored replies and the notes of transfers in the cache directory, asks no
node and changes nothing. What it knows is only as new as the last answer to ``!ota``, so it
always says how old that is. Names no transport and no send API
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
from meshprovision.cli.dm_next import next_after_progress
from meshprovision.cli.dm_options import json_option
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.known_nodes import print_if_unknown
from meshprovision.dm.estimate import estimate_text, percent, span_text
from meshprovision.dm.progress import node_progress
from meshprovision.dm.seeds import SEEDS_FILENAME
from meshprovision.hints_dm import airtime_text

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.dm.estimate import Estimate
    from meshprovision.dm.progress import Holding, Progress, Sending, Transfer
    from meshprovision.nodeid import NodeId

__all__ = ["ask_ota", "dm_progress", "estimate_json", "warn_of_future"]

_TIME: Final[str] = "%Y-%m-%d %H:%M:%S"


@click.command(
    name="progress",
    cls=MeshCommand,
    epilog=examples("mesh dm progress deadbe01"),
    context_settings=CONTEXT_SETTINGS,
)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@json_option
@pass_cli
@handle_cli_errors
def dm_progress(ctx: CliContext, *, node_id: NodeId, json_output: bool) -> None:
    """Show how far a firmware transfer of NODE is, and about how long it still takes.

    NODE is the node that sends or the one that receives. Reads only the
    stored answers to !ota and what mesh dm seed noted, and asks no node:
    ask NODE for ota twice, some time apart, to get an estimate.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node.
        json_output: Whether to emit JSON, from ``--json``.
    """
    cache_dir = ctx.trusted_cache_dir(create=False)
    now = time.time()
    known = node_progress(cache_dir, node_id, now=now)
    print_if_unknown(ctx, node_id)
    if known.unusable:
        ctx.warn(
            f"{known.unusable} stored reply file(s) of {node_id.display} cannot be read "
            "and do not count."
        )
    warn_of_future(ctx, known.future)
    if not known.notes_readable:
        ctx.warn(
            f"The notes of transfers ({cache_dir / SEEDS_FILENAME}) cannot be read, so the other "
            "end of a transfer is not shown."
        )
    if json_output:
        echo_json(_progress_json(known, now))
        return
    _print_node(ctx, known, now)
    if known.transfer is not None:
        _print_transfer(ctx, known.transfer, now, shown=node_id.display)
    ctx.require_report_written()
    next_after_progress(ctx, cache_dir, known)


def warn_of_future(ctx: CliContext, count: int) -> None:
    """Tell of answers left out because of their date, if there are any.

    Args:
        ctx: The shared CLI context.
        count: How many.
    """
    if count:
        ctx.warn(
            f"{count} stored reply file(s) are dated in the future (was the clock wrong once?) "
            "and do not count."
        )


def ask_ota(node: str) -> str:
    """Return the command that asks a node how far it is, with a word for the gateway.

    Args:
        node: The node's ``!hex`` label.
    """
    return f"mesh dm ask {node.removeprefix('!')} ota --gateway GW --transmit"


def _when(at: float, now: float) -> str:
    stored = datetime.fromtimestamp(at, tz=UTC)
    return f"stored {stored:{_TIME}} UTC, {span_text(max(0.0, now - at))} ago"


def _count(done: int, total: int) -> str:
    return f"{done} of {total} parts ({percent(done, total)} %)"


def _print_estimate(ctx: CliContext, node: str, found: Sending | Holding, now: float) -> None:
    if found.estimate is None:
        return
    age = max(0.0, now - found.at)
    text = estimate_text(found.estimate, age=age, ask=ask_ota(node))
    if text:
        ctx.info(f"    {text}")


def _print_node(ctx: CliContext, known: Progress, now: float) -> None:
    """Print what the node itself last said."""
    node, holds, sends = known.node.display, known.holds, known.sends
    if known.has_unread:
        ctx.warn(
            f"mesh cannot read the newest answer of {node} to !ota; `mesh dm show "
            f"{known.node.hex}` prints it. This goes by what it can read."
        )
    if holds is None:
        ctx.info(f"No answer of {node} to !ota is stored.")
    else:
        ctx.info(f"{node}, by its last answer to !ota, {_when(holds.at, now)}:")
        if holds.total:
            image = f"{holds.version}, {holds.state}, {_count(holds.done, holds.total)}"
        else:
            image = holds.state or "not named"
        ctx.info(f"  image it holds: {image}")
        _print_estimate(ctx, node, holds, now)
    if sends is None:
        return
    when = "" if holds is not None and holds.at == sends.at else f", {_when(sends.at, now)}"
    count = _count(sends.done, sends.total)
    ctx.info(f"  image it sends to {sends.target}: {sends.state}, {count}{when}")
    if share := airtime_text(sends.fields):
        ctx.info(f"    {share}")
    _print_estimate(ctx, node, sends, now)


def _print_transfer(ctx: CliContext, pair: Transfer, now: float, *, shown: str) -> None:
    """Print both ends of the transfer mesh noted; the estimate of ``shown`` is above it."""
    note = pair.note
    asked = datetime.fromtimestamp(note.asked_at, tz=UTC)
    if note.finished_at is None:
        state = "not known to be over"
    else:
        state = "verified" if note.received else f"over, not finished: {note.state}"
    ctx.info(f"Transfer {note.node} -> {note.target}, asked for {asked:{_TIME}} UTC; {state}:")
    sender, receiver = pair.sender, pair.receiver
    if sender is None:
        ctx.info(f"  sender {note.node}: nothing stored since then")
    else:
        count = _count(sender.done, sender.total)
        ctx.info(f"  sender {note.node}: {count} confirmed, {_when(sender.at, now)}")
        if note.node != shown:
            _print_estimate(ctx, note.node, sender, now)
    if receiver is None:
        ctx.info(f"  receiver {note.target}: nothing stored since then")
    elif pair.is_other_image:
        ctx.info(
            f"  receiver {note.target}: holds another image, {receiver.version or 'none'}, "
            f"{_when(receiver.at, now)}"
        )
    else:
        count = _count(receiver.done, receiver.total)
        ctx.info(f"  receiver {note.target}: {count} there, {_when(receiver.at, now)}")
        if note.target != shown:
            _print_estimate(ctx, note.target, receiver, now)


def estimate_json(found: Estimate | None) -> dict[str, object] | None:
    """Render an estimate for ``--json``.

    Args:
        found: The estimate, if there is one.
    """
    if found is None:
        return None
    return {
        "basis": found.basis.value,
        "samples": found.samples,
        "parts_per_hour": None if found.per_hour is None else round(found.per_hour, 2),
        "seconds_left": None if found.seconds_left is None else round(found.seconds_left),
        "ask_again_seconds": round(found.ask_again_seconds),
        "span_seconds": round(found.span_seconds),
        "widest_gap_seconds": round(found.widest_gap_seconds),
        "still_seconds": round(found.still_seconds),
        "new_parts": found.new_parts,
        "cut_off_by": None if found.cut_off_by is None else found.cut_off_by.value,
    }


def _end_json(found: Sending | Holding, now: float) -> dict[str, object]:
    """Render what both kinds of ends have."""
    return {
        "stored_at": datetime.fromtimestamp(found.at, tz=UTC).isoformat(),
        "age_seconds": round(max(0.0, now - found.at)),
        "state": found.state,
        "version": found.version or None,
        "done": found.done,
        "total": found.total,
        "percent": percent(found.done, found.total),
        "estimate": estimate_json(found.estimate),
    }


def _holds_json(found: Holding | None, now: float) -> dict[str, object] | None:
    return None if found is None else _end_json(found, now)


def _sends_json(found: Sending | None, now: float) -> dict[str, object] | None:
    if found is None:
        return None
    return {
        "target_id": found.target.removeprefix("!"),
        **_end_json(found, now),
        "airtime_percent": found.fields.get("seed_airtime_percent"),
    }


def _progress_json(known: Progress, now: float) -> dict[str, object]:
    pair = known.transfer
    transfer: dict[str, object] | None = None
    if pair is not None:
        note = pair.note
        finished = note.finished_at
        transfer = {
            "node_id": note.node.removeprefix("!"),
            "target_id": note.target.removeprefix("!"),
            "asked_at": datetime.fromtimestamp(note.asked_at, tz=UTC).isoformat(),
            "finished_at": (
                None if finished is None else datetime.fromtimestamp(finished, tz=UTC).isoformat()
            ),
            "state": None if finished is None else note.state or "verified",
            "sender": _sends_json(pair.sender, now),
            "receiver": _holds_json(pair.receiver, now),
            "receiver_holds_other_image": pair.is_other_image,
        }
    return {
        "node_id": known.node.hex,
        "holds": _holds_json(known.holds, now),
        "sends": _sends_json(known.sends, now),
        "transfer": transfer,
        "newest_unread": known.has_unread,
        "unusable": known.unusable,
        "future_dated": known.future,
    }

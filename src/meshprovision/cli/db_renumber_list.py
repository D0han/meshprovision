"""``mesh db renumber`` without arguments: list the nodes to renumber. Never writes.

A candidate is one of our active rows whose recorded public key was heard,
in the key data ``mesh network`` stored, advertised on the id firmware 2.8
derives from it (:func:`~meshprovision.health.keys.stored_key_moves`: the
same evidence ``mesh network keys`` calls a *migration*). Offline: the
stored data is read, never fetched. Each candidate is checked with the
guards a move would apply (:func:`~meshprovision.health.keys.renumber_refusal`),
so a command printed is one that runs, and a refused one says why. The
database is opened read-only first, so one that cannot be read fails the
command as every ``mesh db`` command does. Key digests only, never a key.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final

from meshprovision.cli.command_text import invocation_globals
from meshprovision.cli.common import echo_json
from meshprovision.health.keys import StoredMoves, stored_key_moves
from meshprovision.network.freshness import age_text
from meshprovision.network.render_common import iso, time_text
from meshprovision.network.render_keycheck import move_hint, move_json
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.network.freshness import RegionAge

__all__ = ["NOT_HEARD_NOTE", "list_candidates"]

NOT_HEARD_NOTE: Final[str] = (
    "Only nodes heard with their key on the default channel are listed: "
    "`mesh db renumber OLD` still moves any other to the id derived from its recorded key."
)
"""Said after every list: the key data sees only default-channel NodeInfo."""

_NO_DATA: Final[str] = (
    "No key data from mesh network is stored, so no move can be seen: "
    "run `mesh network keys` to collect it."
)

_NO_NODES: Final[str] = "Nothing to renumber: the database has no active nodes."


def list_candidates(ctx: CliContext, *, json_output: bool) -> None:
    """List the rows the stored key data shows renumbered, with the command for each.

    Args:
        ctx: The shared CLI context.
        json_output: Whether to emit JSON instead of human text.
    """
    with ctx.open_database():
        stored = stored_key_moves(ctx.settings, now=time.time())
    if json_output:
        echo_json(_document(stored))
        return
    _print(ctx, stored)
    ctx.require_report_written()


def _print(ctx: CliContext, stored: StoredMoves) -> None:
    """Print the candidates and the notes about the key data, to stderr."""
    if stored.error is not None:
        ctx.warn(f"The stored key data could not be read: {stored.error}")
    elif not stored.names:
        # The shared cache may hold other fleets' regions: nothing about them here.
        ctx.info(_NO_NODES)
        return
    elif not stored.checked:
        ctx.info(_NO_DATA)
    else:
        for age in stored.ages:
            if age.stale:
                ctx.info(_stale_note(age))
    if not stored.moves:
        ctx.info(_nothing(stored))
    for move in stored.moves:
        regions = ", ".join(map(terminal_safe, move.regions))
        # Named: after OLD's name, a bare "last heard" reads as OLD's.
        heard = f"!{terminal_safe(move.new)} last heard {time_text(move.last_heard)}, {regions}"
        ctx.info(move_hint(move, stored.names.get(move.old), heard))
    ctx.info(NOT_HEARD_NOTE)


def _nothing(stored: StoredMoves) -> str:
    """Say that no move is listed, and why that may not mean there is none."""
    if stored.error is not None:
        return "Nothing known to renumber: the stored key data could not be read."
    if not stored.checked:
        return "Nothing known to renumber: no key data is stored."
    stale = [terminal_safe(age.region) for age in stored.ages if age.stale]
    if stale:
        return (
            f"Nothing known to renumber: the key data of {', '.join(stale)} is over a week "
            "old or was never fetched."
        )
    return "Nothing to renumber."


def _stale_note(age: RegionAge) -> str:
    """Say that a region's key data is missing or over a week old."""
    region = terminal_safe(age.region)
    if age.fetched_at is None:
        return f"{region} key data was never fetched (`mesh network keys` fetches it)."
    return (
        f"{region} key data is {age_text(age.fetched_at, now=time.time())}: a move since "
        "then is not seen (`mesh network keys` refreshes it)."
    )


def _document(stored: StoredMoves) -> dict[str, object]:
    """Build the ``--json`` document."""
    return {
        # The text's line gets the options from ctx.info; the JSON says them itself.
        "candidates": [
            move_json(move, stored.names.get(move.old), options=invocation_globals())
            for move in stored.moves
        ],
        "key_data": {
            "checked": stored.checked,
            "error": stored.error,
            "regions": [
                {"region": age.region, "fetched_at": iso(age.fetched_at), "stale": age.stale}
                for age in stored.ages
            ],
        },
    }

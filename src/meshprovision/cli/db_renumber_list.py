"""``mesh db renumber`` without arguments: list the nodes to renumber. Never writes.

A candidate is one of our active rows whose recorded public key was heard,
in the key data ``mesh network`` stored, advertised on the id firmware 2.8
derives from it (:func:`~meshprovision.health.keys.stored_key_moves`: the
same evidence ``mesh network keys`` calls a *migration*). Offline: the
stored data is read, never fetched. Each candidate is checked with the
guards a move would apply (:func:`~meshprovision.db.renumber.derive_new_id`
and :func:`~meshprovision.db.renumber.check_renumber`, on a read-only
database session), so a command printed is one that runs, and a refused
one says why. Key digests only, never a key.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from meshprovision.cli.common import echo_json
from meshprovision.db import pending_keys
from meshprovision.db.renumber import check_renumber, derive_new_id
from meshprovision.errors import DbError
from meshprovision.health.keys import StoredMoves, stored_key_moves
from meshprovision.network.freshness import age_text
from meshprovision.network.render_common import iso, time_text
from meshprovision.network.render_keycheck import move_hint, move_json
from meshprovision.nodeid import NodeId
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.network.freshness import RegionAge
    from meshprovision.network.keycheck import KeyMove

__all__ = ["NOT_HEARD_NOTE", "list_candidates"]

NOT_HEARD_NOTE: Final[str] = (
    "Only nodes heard with their key on the default channel are listed: "
    "`mesh db renumber OLD` still moves any other to the id derived from its recorded key."
)
"""Said after every list: the key data sees only default-channel NodeInfo."""

_NO_DATA: Final[str] = (
    "No `mesh network` key data is stored, so no move can be seen: "
    "run `mesh network keys` to collect it."
)


@dataclass(frozen=True, slots=True)
class _Candidate:
    """A move the key data shows, with why a renumber would refuse it (``None``: it runs)."""

    move: KeyMove
    refused: str | None


def list_candidates(ctx: CliContext, *, json_output: bool) -> None:
    """List the rows the stored key data shows renumbered, with the command for each.

    Args:
        ctx: The shared CLI context.
        json_output: Whether to emit JSON instead of human text.
    """
    with ctx.open_database() as db:
        stored = stored_key_moves(ctx.settings, now=time.time())
        candidates = tuple(_Candidate(move, _refusal(db, move)) for move in stored.moves)
    if json_output:
        echo_json(_document(stored, candidates))
        return
    _print(ctx, stored, candidates)
    ctx.require_report_written()


def _refusal(db: DbSession, move: KeyMove) -> str | None:
    """Tell why ``mesh db renumber OLD`` would refuse this move, ``None`` when it would run."""
    old, new = NodeId.from_hex(move.old), NodeId.from_hex(move.new)
    pending = pending_keys.load_pending(db.path, old)
    pending_public = pending.public if pending is not None else None
    try:
        derived = derive_new_id(db.nodes, db.keys, old=old, pending_public=pending_public)
        if derived.new != new:
            return (
                f"the id derived from its {derived.source.label} is {derived.new.display}, "
                f"not {new.display}"
            )
        check_renumber(
            db.nodes,
            db.keys,
            old=old,
            new=new,
            pending_public=pending_public,
            new_has_pending=pending_keys.load_pending(db.path, new) is not None,
        )
    except DbError as exc:
        return exc.message
    return None


def _print(ctx: CliContext, stored: StoredMoves, candidates: tuple[_Candidate, ...]) -> None:
    """Print the candidates and the notes about the key data, to stderr."""
    if stored.error is not None:
        ctx.warn(f"The stored key data could not be read: {stored.error}")
    elif not stored.checked:
        ctx.info(_NO_DATA)
    else:
        for age in stored.ages:
            if age.stale:
                ctx.info(_stale_note(age))
    if not candidates:
        ctx.info("Nothing to renumber.")
    for candidate in candidates:
        move = candidate.move
        name = stored.names.get(move.old)
        regions = ", ".join(map(terminal_safe, move.regions))
        heard = f"last heard {time_text(move.last_heard)}, {regions}"
        if candidate.refused is None:
            ctx.info(f"{move_hint(move, name)} ({heard})")
        else:
            who = f"!{move.old}" + (f" {name}" if name else "")
            ctx.info(
                f"{who}: heard as !{move.new} on firmware 2.8 ({heard}), but a renumber is "
                f"refused: {candidate.refused}"
            )
    ctx.info(NOT_HEARD_NOTE)


def _stale_note(age: RegionAge) -> str:
    """Say that a region's key data is missing or over a week old."""
    region = terminal_safe(age.region)
    if age.fetched_at is None:
        return f"{region} key data was never fetched (`mesh network keys` fetches it)."
    return (
        f"{region} key data is {age_text(age.fetched_at, now=time.time())}: a move since "
        "then is not seen (`mesh network keys` refreshes it)."
    )


def _document(stored: StoredMoves, candidates: tuple[_Candidate, ...]) -> dict[str, object]:
    """Build the ``--json`` document."""
    return {
        "candidates": [
            {**move_json(c.move, stored.names.get(c.move.old)), "refused": c.refused}
            for c in candidates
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

"""Keeps when ``mesh probe`` asked a node for its node info, and leaves out a vain request.

The rule is in :mod:`meshprovision.learn.asked`. Names no transport, and no key goes to the file.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from meshprovision.cli.recording import time_text
from meshprovision.dm.estimate import span_text
from meshprovision.learn.asked import Asked, note_asked, silent_until
from meshprovision.probe.collect import Outcome
from meshprovision.remote.plan_types import Finding, ProbeNoteCode
from meshprovision.remote.probe_plan import ProbeKind

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.probe_run import ProbeRun

__all__ = ["left_out_finding", "note_node_info"]

_FORCE: Final[str] = "--force-node-info asks all the same"


def left_out_finding(asked: Asked | None, *, database: str, now: float) -> Finding | None:
    """Say why node info is not asked for, ``None`` when it is.

    Args:
        asked: The last request of this gateway to the node.
        database: The database in use, by :func:`meshprovision.learn.journal.database_name`.
        now: The time, in Unix seconds.
    """
    at = datetime.fromtimestamp(now, tz=UTC)
    until = silent_until(asked, at)
    if asked is None or until is None:
        return None
    then, end = time_text(asked.at, at), time_text(until, at)
    if asked.is_answered:
        kept = "recorded" if asked.recorded_in == database else "not recorded in this database"
        said = (
            f"answered at {then} ({kept}); a node sends it to the same asker once in 12 hours, so "
            f"not again before {end}"
        )
    else:
        ago = span_text((at - asked.at).total_seconds())
        said = f"asked {ago} ago, unanswered; the node will probably stay silent until {end}"
    return Finding(ProbeNoteCode.NODE_INFO_LEFT_OUT, f"node info is left out: {said}. {_FORCE}.")


def note_node_info(cache_dir: Path, run: ProbeRun, *, recorded_in: str = "") -> None:
    """Keep that a probe asked for node info, unless another device may have answered.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        run: The probe, once it is over.
        recorded_in: The database its answers were written to or agree with, ``""`` for none.
    """
    result, sent_at = run.result, run.node_info_at
    reply = None if result is None else result.reply(ProbeKind.NODE_INFO)
    if result is None or reply is None or sent_at is None or result.other_key:
        return
    if reply.outcome not in (Outcome.ANSWERED, Outcome.NO_ANSWER):
        return
    is_answered = reply.outcome is Outcome.ANSWERED
    at = reply.at if is_answered and reply.at is not None else sent_at
    note_asked(
        cache_dir,
        Asked(
            gateway=result.gateway.hex,
            node=result.node.hex,
            at=datetime.fromtimestamp(min(at, time.time()), tz=UTC),
            is_received=reply.is_acknowledged,
            is_answered=is_answered,
            recorded_in=recorded_in if is_answered else "",
        ),
    )

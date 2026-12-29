"""How long a firmware transfer still takes, worked out from what a node said of it over time.

Every answer to ``!ota`` counts the parts so far, so two answers give a rate. The rate counts
only between answers about the same image between which nothing was seen to start over; what
cut the row off is told, never averaged over. Nothing here knows what a node does now: the
time left is counted from the newest answer.

Pure: the standard library only, no clock.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

__all__ = [
    "GAP_SECONDS",
    "MIN_WAIT_SECONDS",
    "STALL_SECONDS",
    "Basis",
    "Break",
    "Estimate",
    "Sample",
    "ask_again_after",
    "ask_again_text",
    "estimate",
    "estimate_text",
    "percent",
    "rate_text",
    "span_text",
    "speed_text",
]

_MINUTE: Final[int] = 60
_HOUR: Final[int] = 3600
_DAY: Final[int] = 24 * _HOUR

GAP_SECONDS: Final[int] = 6 * _HOUR
"""Answers further apart than this may hide a pause or a new start, so that is said."""

STALL_SECONDS: Final[int] = 30 * _MINUTE
"""How long without a new part before a transfer may have stalled; less can be chance."""

MIN_SPAN_SECONDS: Final[int] = _MINUTE
"""Answers closer together were pasted, as two commands to a node are further apart."""

MIN_WAIT_SECONDS: Final[int] = 15 * _MINUTE
"""The shortest wait suggested before a node is asked again, as each question costs airtime."""

_USUAL_WAIT_SECONDS: Final[int] = _HOUR
"""The wait suggested while no rate is known."""

_ASKS_PER_TRANSFER: Final[int] = 10
_EXACT_MINUTES_BELOW: Final[int] = 10
_MINUTES_ONLY_BELOW: Final[int] = 120
_HOURS_ONLY_BELOW: Final[int] = 72


class Basis(StrEnum):
    """What the answers allow to say; the ``basis`` of ``--json``."""

    RATE = "rate"
    ONE_SAMPLE = "one_sample"
    TOO_CLOSE = "too_close"
    NO_PROGRESS = "no_progress"
    STALLED = "stalled"
    ALL_PARTS = "all_parts"
    NOT_RUNNING = "not_running"


class Break(StrEnum):
    """Why older answers do not count; the ``cut_off_by`` of ``--json``."""

    RESTART = "restart"
    OTHER_IMAGE = "other_image"


@dataclass(frozen=True, slots=True)
class Sample:
    """What one answer says of a transfer.

    Attributes:
        at: When it was stored, in Unix seconds.
        done: The parts there were then.
        total: The parts there are.
        key: What tells transfers apart: the other node and the version, as far as known.
        running: Whether the transfer was going on.
    """

    at: float
    done: int = 0
    total: int = 0
    key: str = ""
    running: bool = False


@dataclass(frozen=True, slots=True)
class Estimate:
    """What the answers say of the speed of a transfer.

    Attributes:
        basis: What they allow to say.
        samples: How many answers it rests on.
        per_hour: The parts per hour, only with :attr:`Basis.RATE`.
        seconds_left: The time left from the newest answer on, only with :attr:`Basis.RATE`.
        ask_again_seconds: How long after the newest answer to ask again.
        span_seconds: The time from the first of them to the newest.
        widest_gap_seconds: The longest time between two of them.
        still_seconds: How long before the newest answer the count already stood where it is.
        cut_off_by: Why older answers do not count, if there are any that do not.
    """

    basis: Basis
    samples: int = 1
    per_hour: float | None = None
    seconds_left: float | None = None
    ask_again_seconds: float = _USUAL_WAIT_SECONDS
    span_seconds: float = 0.0
    widest_gap_seconds: float = 0.0
    still_seconds: float = 0.0
    cut_off_by: Break | None = None

    @property
    def has_wide_gap(self) -> bool:
        """Whether two of the answers are so far apart that much can have happened between."""
        return self.widest_gap_seconds > GAP_SECONDS


def _same_run(samples: Sequence[Sample]) -> tuple[list[Sample], Break | None]:
    """Walk back from the newest answer as long as the count only grew."""
    run = [samples[-1]]
    for index in range(len(samples) - 2, -1, -1):
        older, newer = samples[index], run[0]
        if older.running and (older.key, older.total) != (newer.key, newer.total):
            return run, Break.OTHER_IMAGE
        if older.running and older.done <= newer.done:
            run.insert(0, older)
            continue
        # A pause only matters when something was sent before it.
        had_more = any(sample.running for sample in samples[: index + 1])
        return run, Break.RESTART if had_more else None
    return run, None


def estimate(samples: Sequence[Sample]) -> Estimate | None:
    """Work out the rate and the time left.

    Args:
        samples: What each answer says, the oldest first.

    Returns:
        ``None`` without an answer.
    """
    if not samples:
        return None
    newest = samples[-1]
    if not newest.running:
        return Estimate(Basis.NOT_RUNNING)
    run, cut_off_by = _same_run(samples)
    span = newest.at - run[0].at
    gaps = [later.at - earlier.at for earlier, later in itertools.pairwise(run)]
    still = newest.at - next(sample.at for sample in run if sample.done == newest.done)
    gained = newest.done - run[0].done
    basis = Basis.RATE
    if newest.done >= newest.total:
        basis = Basis.ALL_PARTS
    elif len(run) == 1:
        basis = Basis.ONE_SAMPLE
    elif span < MIN_SPAN_SECONDS:
        basis = Basis.TOO_CLOSE
    elif still >= STALL_SECONDS:
        basis = Basis.STALLED
    elif not gained:
        basis = Basis.NO_PROGRESS
    per_hour = left = None
    if basis is Basis.RATE:
        per_hour = gained * _HOUR / span
        left = (newest.total - newest.done) * _HOUR / per_hour
    return Estimate(
        basis=basis,
        samples=len(run),
        per_hour=per_hour,
        seconds_left=left,
        ask_again_seconds=ask_again_after(per_hour, left, newest.total),
        span_seconds=span,
        widest_gap_seconds=max(gaps, default=0.0),
        still_seconds=still,
        cut_off_by=cut_off_by,
    )


def ask_again_after(per_hour: float | None, left: float | None, total: int) -> float:
    """Return how long to wait between two questions, in seconds.

    Args:
        per_hour: The parts per hour, or ``None``.
        left: The time left, in seconds, or ``None``.
        total: The parts there are.

    Returns:
        About a tenth of the transfer, or what is left of it if that is shorter; never under
        :data:`MIN_WAIT_SECONDS`, nor over :data:`GAP_SECONDS`.
    """
    if per_hour is None or left is None:
        return _USUAL_WAIT_SECONDS
    tenth = total * _HOUR / per_hour / _ASKS_PER_TRANSFER
    return min(GAP_SECONDS, max(MIN_WAIT_SECONDS, min(tenth, left)))


def percent(done: int, total: int) -> int:
    """Return the share that is there, rounded down: 100 only when nothing is missing.

    Args:
        done: The parts that are there.
        total: The parts there are; 0 gives 0.
    """
    return done * 100 // total if total else 0


def span_text(seconds: float) -> str:
    """Return a length of time, rounded to what an estimate is worth.

    Args:
        seconds: The time, 0 or more.
    """
    minutes = seconds / _MINUTE
    if minutes < _EXACT_MINUTES_BELOW:
        return f"{max(1, round(minutes))} min"
    if minutes < _MINUTES_ONLY_BELOW:
        rounded = 5 * round(minutes / 5)
        return f"{rounded // 60} h" if rounded in (60, 120) else f"{rounded} min"
    if seconds < _HOURS_ONLY_BELOW * _HOUR:
        return f"{round(seconds / _HOUR)} h"
    return f"{round(seconds / _DAY)} days"


def rate_text(per_hour: float) -> str:
    """Return a rate in words.

    Args:
        per_hour: The parts per hour, over 0.
    """
    if per_hour < 0.1:
        return "under 0.1 parts per hour"
    rounded = round(per_hour, 1)
    return f"{rounded:.{0 if rounded >= 10 else 1}f} parts per hour"


def speed_text(found: Estimate | None) -> str:
    """Say in a few words how fast a transfer goes, for the end of a clause.

    Args:
        found: The estimate, if there is one.

    Returns:
        ``""`` when the answers do not tell, else a text that starts with a comma.
    """
    if found is None:
        return ""
    if found.basis is Basis.STALLED:
        return f", no new part in {span_text(found.still_seconds)}: it may have stalled"
    if found.per_hour is None or found.seconds_left is None:
        return ""
    gap = (
        f" (from answers up to {span_text(found.widest_gap_seconds)} apart)"
        if found.has_wide_gap
        else ""
    )
    return f", about {span_text(found.seconds_left)} more at {rate_text(found.per_hour)}{gap}"


def ask_again_text(found: Estimate | None, age: float) -> str:
    """Say when to ask the node again.

    Args:
        found: The estimate, if there is one.
        age: How old the newest answer is, in seconds.

    Returns:
        ``Ask again`` and, unless that time has passed, in how long.
    """
    wait = (_USUAL_WAIT_SECONDS if found is None else found.ask_again_seconds) - age
    return f"Ask again in about {span_text(wait)}" if wait > 0 else "Ask again"


_CUT_OFF: Final[dict[Break, str]] = {
    Break.RESTART: "Older answers do not count: the transfer stopped or its count went back.",
    Break.OTHER_IMAGE: "Older answers do not count: they are about another image or transfer.",
}


def _no_rate_text(found: Estimate) -> str:
    span = span_text(found.span_seconds)
    texts = {
        Basis.ONE_SAMPLE: "a rate needs a second answer",
        Basis.TOO_CLOSE: "the answers were stored within a minute, so they give no rate",
        Basis.NO_PROGRESS: f"no new part in the {span} between the {found.samples} answers, "
        "which may be too short to tell",
        Basis.STALLED: f"no new part in the last {span_text(found.still_seconds)} before the "
        "newest answer: the transfer may have stalled",
    }
    return texts[found.basis]


def estimate_text(found: Estimate, *, age: float, ask: str) -> str:
    """Say in full what the answers tell of the time left, and what they do not.

    Args:
        found: The estimate.
        age: How old the newest answer is, in seconds.
        ask: The command that gets another answer.

    Returns:
        Some sentences, ``""`` when the transfer was over by the newest answer.
    """
    if found.basis is Basis.NOT_RUNNING:
        return ""
    if found.basis is Basis.ALL_PARTS:
        return "Every part is there. The receiving node checks the image next."
    cut = "" if found.cut_off_by is None else f" {_CUT_OFF[found.cut_off_by]}"
    gap = (
        f" Some are {span_text(found.widest_gap_seconds)} apart: a pause or a new start between "
        "them would not show."
        if found.has_wide_gap
        else ""
    )
    if found.per_hour is None or found.seconds_left is None:
        return (
            f"No estimate: {_no_rate_text(found)}.{gap}{cut} {ask_again_text(found, age)}: `{ask}`."
        )
    return (
        f"About {span_text(found.seconds_left)} left at the newest answer, {span_text(age)} ago, "
        f"at {rate_text(found.per_hour)}: by {found.samples} answers over "
        f"{span_text(found.span_seconds)}.{gap}{cut}"
    )

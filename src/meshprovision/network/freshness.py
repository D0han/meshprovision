"""When stored region key data is too old to rely on, and how far back a catch-up asks. Pure.

One staleness rule (:func:`is_stale`) serves every caller: the refresher's
weekly budget (``RegionRefresher(max_age=...)``), the pre-flight mesh key
check of ``mesh provision``, ``mesh admin bootstrap`` and ``mesh adopt``,
``mesh health``'s key summary and ``mesh network keys``' stale note.

A region is *stale* when it was never fetched, when its recorded fetch is
dated beyond the clock-skew allowance into the future (the same rule as the
refresher's), or when its fetch is more than :data:`KEY_DATA_MAX_AGE_SECONDS`
old. Exactly a week old is not stale.

:func:`catchup_since` bounds what a refresh after a long gap asks for:
lorastats keeps about a day of raw packets, so asking further back only
streams rows (up to the size cap) that cannot exist.

This module imports nothing that reads files or the network (no
``httpx``, ``pathlib``, :mod:`meshprovision.cache` or
:mod:`meshprovision.db`); ``tests/unit/test_import_contracts.py`` holds it
to that.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from meshprovision.health.history import DAY_SECONDS, HOUR_SECONDS, floor_hour
from meshprovision.health.packets import FUTURE_SKEW_SECONDS

__all__ = [
    "CATCHUP_MAX_SPAN_SECONDS",
    "KEY_DATA_MAX_AGE_SECONDS",
    "RegionAge",
    "age_text",
    "catchup_since",
    "is_stale",
    "region_ages",
]

KEY_DATA_MAX_AGE_SECONDS: Final[float] = 7.0 * DAY_SECONDS
"""Stored key data older than this (one week) is stale and fetched again when allowed."""

CATCHUP_MAX_SPAN_SECONDS: Final[float] = 24.0 * HOUR_SECONDS
"""The furthest back a catch-up asks (lorastats keeps about one day of raw packets).

A first fetch (never fetched) sends no ``since`` and so asks for everything
lorastats keeps; only a too-large answer is asked again for a day, then
for halved windows (see :mod:`meshprovision.network.refresh`).
"""


@dataclass(frozen=True, slots=True)
class RegionAge:
    """How old one region's stored data is.

    Attributes:
        region: The region.
        fetched_at: Its last recorded fetch, epoch seconds, ``None`` when
            never fetched (or its state is unreadable).
        stale: Whether :func:`is_stale` holds for it.
    """

    region: str
    fetched_at: float | None
    stale: bool


def is_stale(
    fetched_at: float | None, *, now: float, max_age: float = KEY_DATA_MAX_AGE_SECONDS
) -> bool:
    """Tell whether data last fetched at ``fetched_at`` is too old to rely on.

    Args:
        fetched_at: The last fetch, epoch seconds, ``None`` when never fetched.
        now: The current time, epoch seconds.
        max_age: The oldest data that is still fresh, seconds (inclusive).

    Returns:
        ``True`` when never fetched, dated beyond the clock-skew allowance
        into the future, or more than ``max_age`` old.
    """
    if fetched_at is None or fetched_at > now + FUTURE_SKEW_SECONDS:
        return True
    return now - fetched_at > max_age


def region_ages(states: Mapping[str, float | None], *, now: float) -> tuple[RegionAge, ...]:
    """Describe each region's data age, in the mapping's order.

    Args:
        states: Each region's last fetch (``None``: never fetched).
        now: The current time, epoch seconds.

    Returns:
        One :class:`RegionAge` per region.
    """
    return tuple(
        RegionAge(region, fetched_at, is_stale(fetched_at, now=now))
        for region, fetched_at in states.items()
    )


def catchup_since(previous: float | None, *, now: float) -> int | None:
    """Return the hour a catch-up asks from, at most :data:`CATCHUP_MAX_SPAN_SECONDS` back.

    Args:
        previous: The region's previous fetch, ``None`` when never fetched.
        now: The current time, epoch seconds.

    Returns:
        ``None`` for a first fetch: no ``since``, so it asks for everything
        lorastats keeps (no 24 h bound; a too-large answer is asked again
        for the last day, then for halved windows, see
        :mod:`meshprovision.network.refresh`); else the
        start of the hour of the previous fetch (never later than now), but
        no earlier than the start of the hour a day before now. The hours
        between an older previous fetch and that start stay unanswered.
    """
    if previous is None:
        return None
    return floor_hour(max(min(previous, now), now - CATCHUP_MAX_SPAN_SECONDS))


def age_text(fetched_at: float | None, *, now: float) -> str:
    """Say how old a region's data is, for the stale notes.

    Args:
        fetched_at: The last fetch, epoch seconds, ``None`` when never fetched.
        now: The current time, epoch seconds.

    Returns:
        ``never fetched``, ``dated in the future``, ``less than 1 h old``,
        ``3 h old``, ``1 day old`` or ``9 days old``.
    """
    if fetched_at is None:
        return "never fetched"
    if fetched_at > now + FUTURE_SKEW_SECONDS:
        return "dated in the future"
    age = max(now - fetched_at, 0.0)
    if age < HOUR_SECONDS:
        return "less than 1 h old"
    if age < DAY_SECONDS:
        return f"{int(age // HOUR_SECONDS)} h old"
    days = int(age // DAY_SECONDS)
    return f"{days} day old" if days == 1 else f"{days} days old"

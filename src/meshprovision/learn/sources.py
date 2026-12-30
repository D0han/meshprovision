"""What loranet and lorastats say of a node, as facts that may be recorded, and what differs.

Both only pass on what they heard, and neither gives the node's key, so what they say goes in as
:attr:`~meshprovision.learn.decide.Trust.AGGREGATOR`. When it was so matters most:

- loranet has the firmware version from a node's map report, so it is as old as that, however
  lately the node was heard. The report has the hardware model, names, role and region too;
  they are at least as new as it.
- lorastats says when the node was last heard, not when it gave its hardware model, names or
  role. Such an undated value fills an empty cell, and is reported when it differs.

Pure: no I/O and no clock.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from meshprovision.datasources.base import SOURCE_LORANET
from meshprovision.enums import hw_model_table, region_table, role_table
from meshprovision.learn.decide import (
    CLOCK_GRACE,
    KEY_COLUMN,
    Fact,
    Observation,
    Row,
    Trust,
    is_future,
)

if TYPE_CHECKING:
    from meshprovision.datasources.models import NodeObservation

__all__ = [
    "REPORT_ONLY",
    "Difference",
    "compared_cell",
    "facts_of",
    "firmware_text",
    "model_name",
    "name_differences",
    "newest_facts",
    "role_name",
]

REPORT_ONLY: Final[tuple[str, ...]] = ("short_name", "long_name", "role", "region", KEY_COLUMN)
"""What is compared with the row and never written: a person decides it."""

_FIRMWARE_RE: Final[re.Pattern[str]] = re.compile(
    r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:\.[0-9A-Za-z]{1,16})?"
)
"""A whole version; the fourth part is a commit hash or the fork's commit time."""

_NO_MODEL: Final[frozenset[str]] = frozenset({"UNSET", "PRIVATE_HW"})
"""Models that say no more than an empty cell."""


@dataclass(frozen=True, slots=True)
class Difference:
    """Something a source says that the row does not.

    Attributes:
        column: The column.
        recorded: What the row has.
        fact: What the source says.
    """

    column: str
    recorded: str
    fact: Fact


def facts_of(observation: NodeObservation) -> Mapping[str, Fact]:
    """Return what one source says of a node, by column, each value valid and dated.

    Args:
        observation: The source's observation.

    Returns:
        Nothing when the source does not say when it heard the node.
    """
    reported = observation.last_map_report if observation.source == SOURCE_LORANET else None
    at = reported or observation.last_seen
    if at is None:
        return {}
    values = {
        "firmware_version": firmware_text(observation.firmware_version),
        "hw_model": model_name(observation.hw_model),
        "role": role_name(observation.role),
        "region": _named(region_table().try_name, observation.region, frozenset({"UNSET"})),
        "short_name": (observation.short_name or "").strip(),
        "long_name": (observation.long_name or "").strip(),
    }
    return {
        column: Fact(value, observation.source, at, is_dated=reported is not None)
        for column, value in values.items()
        if value
    }


def newest_facts(observations: Iterable[NodeObservation], *, now: float) -> Observation:
    """Put together what several sources say of one node: of each column the best dated value.

    Args:
        observations: The observations of one node.
        now: The time, in Unix seconds; what is dated after it does not count.
    """
    clock = datetime.fromtimestamp(now, tz=UTC)
    best: dict[str, Fact] = {}
    for observation in observations:
        for column, stated in facts_of(observation).items():
            if is_future(stated.at, now):
                continue
            # A clock a little ahead must not make a value newer than what the node says next.
            fact = dataclasses.replace(stated, at=min(stated.at, clock))
            other = best.get(column)
            if other is None or (fact.is_dated, fact.at) > (other.is_dated, other.at):
                best[column] = fact
    return Observation(Trust.AGGREGATOR, best)


def name_differences(row: Row, observation: Observation) -> tuple[Difference, ...]:
    """Compare the columns of :data:`REPORT_ONLY` with the row.

    Args:
        row: The node's row.
        observation: From :func:`newest_facts`.

    Returns:
        What differs, unless the row is archived, newer or has nothing there.
    """
    if row.is_archived:
        return ()
    return tuple(
        Difference(column, recorded, fact)
        for column in REPORT_ONLY
        if (fact := observation.facts.get(column)) is not None
        and (recorded := compared_cell(row, column)).strip()
        and recorded.strip() != fact.value
        and _is_after(fact.at, row.last_updated_ts)
    )


def _is_after(at: datetime, updated: datetime | None) -> bool:
    return updated is None or at > updated + CLOCK_GRACE


def compared_cell(row: Row, column: str) -> str:
    """Return what the row has of something compared: a cell, or for the key its reference.

    Args:
        row: The node's row.
        column: A column, or :data:`~meshprovision.learn.decide.KEY_COLUMN`.
    """
    return row.to_row()["public_key_ref" if column == KEY_COLUMN else column]


def model_name(raw: str | None) -> str:
    """Return the canonical name of a hardware model, ``""`` for none that says anything."""
    return _named(hw_model_table().try_name, raw, _NO_MODEL)


def role_name(raw: str | None) -> str:
    """Return the canonical name of a role, ``""`` for an unknown one."""
    return _named(role_table().try_name, raw)


def firmware_text(raw: str | None) -> str:
    """Return a whole firmware version, else ``""``."""
    text = (raw or "").strip().removeprefix("v")
    is_version = _FIRMWARE_RE.fullmatch(text) and not text.startswith("0.0.0")
    return text if is_version else ""


def _named(
    try_name: Callable[[str], str | None], raw: str | None, unknown: frozenset[str] = frozenset()
) -> str:
    """Return a canonical name mesh knows, else ``""``."""
    name = try_name(raw) if raw else None
    return "" if name is None or name in unknown else name

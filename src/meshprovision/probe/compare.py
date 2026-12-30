"""What a probe's answers say that the database row does not.

Only columns of the ``Nodes`` sheet are compared, and only from answers taken for the node's
own. Telemetry and routes have no column. A position counts as another one when it is farther
off than the node's own rounding and a receiver's usual scatter explain.

Pure: no I/O and no clock.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final, Protocol

from meshprovision.dm.parse import device_facts
from meshprovision.probe.collect import Outcome, ProbeResult
from meshprovision.probe.messages import PositionFacts, UserFacts
from meshprovision.remote.probe_plan import ProbeKind

__all__ = ["SCATTER_DEGREES", "Difference", "Row", "differences"]

SCATTER_DEGREES: Final[float] = 0.0002
"""About 20 m of latitude: what a receiver that stands still reports to and fro."""

_SCATTER_METRES: Final[int] = 30
"""The same for the altitude, which is less exact."""


class Row(Protocol):
    """The columns of a node's row that are compared."""

    @property
    def gps_lat(self) -> float | None:
        """Latitude in degrees."""

    @property
    def gps_lon(self) -> float | None:
        """Longitude in degrees."""

    @property
    def gps_alt(self) -> int | None:
        """Altitude in metres."""


@dataclass(frozen=True, slots=True)
class Difference:
    """A cell that an answer contradicts, or fills.

    Attributes:
        column: The column.
        recorded: What the row has, ``""`` for an empty cell.
        answered: What the node answered.
        kind: The request whose answer says so.
        tolerance_metres: For a coordinate, how far off the node's own rounding makes it.
    """

    column: str
    recorded: str
    answered: str
    kind: ProbeKind
    tolerance_metres: int = 0


def differences(result: ProbeResult, row: Row) -> tuple[Difference, ...]:
    """Compare every answer with the row.

    Args:
        result: What the probe found out.
        row: The node's row.

    Returns:
        The differences, in sending order of the requests; none after a key conflict, as then
        nothing shows whose answers these are.
    """
    if result.other_key:
        return ()
    found: list[Difference] = []
    for reply in result.replies:
        if reply.outcome is not Outcome.ANSWERED:
            continue
        if isinstance(reply.facts, UserFacts):
            found.extend(_texts(row, reply.facts.columns, reply.kind))
        elif isinstance(reply.facts, PositionFacts):
            found.extend(_position(row, reply.facts))
        elif reply.version is not None:
            found.extend(_texts(row, device_facts(reply.version), reply.kind))
    return tuple(found)


def _texts(row: Row, stated: Mapping[str, str], kind: ProbeKind) -> list[Difference]:
    return [
        Difference(column, recorded, value, kind)
        for column, value in stated.items()
        if (recorded := str(getattr(row, column)).strip()) != value
    ]


def _position(row: Row, facts: PositionFacts) -> list[Difference]:
    near = max(SCATTER_DEGREES, facts.tolerance_degrees)
    pairs = (("gps_lat", row.gps_lat, facts.latitude), ("gps_lon", row.gps_lon, facts.longitude))
    found: list[Difference] = []
    if any(recorded is None or abs(recorded - value) > near for _, recorded, value in pairs):
        found = [
            Difference(
                column,
                _shown(recorded),
                _shown(value),
                ProbeKind.POSITION,
                facts.tolerance_metres,
            )
            for column, recorded, value in pairs
        ]
    recorded, altitude = row.gps_alt, facts.altitude
    if altitude is not None and (recorded is None or abs(recorded - altitude) > _SCATTER_METRES):
        found.append(Difference("gps_alt", _shown(recorded), _shown(altitude), ProbeKind.POSITION))
    return found


def _shown(value: float | None) -> str:
    return "" if value is None else str(value) if isinstance(value, int) else f"{value:.5f}"

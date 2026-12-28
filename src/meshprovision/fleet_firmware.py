"""Which nodes run an older build of the nightly fork than the newest known one.

The work behind ``mesh fleet firmware``. Pure: it reads the ``Nodes`` rows
it is given, and no file, device or network. Only versions of the fork are
compared, by their fourth part (:func:`~meshprovision.firmware.
fork_build_number`): an upstream version ends in a commit hash, which says
nothing about its age.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from meshprovision.firmware import FirmwareOrigin, firmware_origin, fork_build_number

if TYPE_CHECKING:
    from collections.abc import Iterable

    from meshprovision.db.node_record import NodeRecord

__all__ = ["FirmwareReport", "LatestSource", "NodeFirmware", "report_firmware"]


class LatestSource(StrEnum):
    """Where the version the nodes are compared with comes from."""

    OPTION = "option"
    DATABASE = "database"


@dataclass(frozen=True, slots=True)
class NodeFirmware:
    """One node's firmware.

    Attributes:
        record: The node's row.
        origin: Whether its version is the fork's or upstream's.
        behind: Whether it runs an older fork build than the latest one;
            ``None`` when its version is not the fork's.
    """

    record: NodeRecord
    origin: FirmwareOrigin
    behind: bool | None


@dataclass(frozen=True, slots=True)
class FirmwareReport:
    """The firmware of some nodes, compared with one fork version.

    Attributes:
        latest: The fork version compared with, ``None`` when none is known.
        latest_source: Where :attr:`latest` comes from, ``None`` without one.
        nodes: The nodes, in the order given.
        newer_than_latest: Those of them that run a newer fork build than
            :attr:`latest`, which only a given one can be older than.
    """

    latest: str | None
    latest_source: LatestSource | None
    nodes: tuple[NodeFirmware, ...]
    newer_than_latest: tuple[NodeFirmware, ...]


def _build_number(record: NodeRecord) -> int:
    """The number of a node's fork build, -1 (older than any) for no fork version."""
    number = fork_build_number(record.firmware_version)
    return -1 if number is None else number


def report_firmware(
    reported: Iterable[NodeRecord], records: Iterable[NodeRecord], *, latest: str | None = None
) -> FirmwareReport:
    """Compare nodes' fork versions with the latest one.

    Archived rows are left out, both of the report and of the search for
    the newest version.

    Args:
        reported: The rows to report on.
        records: Every row, to find the newest fork version in.
        latest: The latest fork version, when the operator gave it.

    Returns:
        The report.

    Raises:
        ValueError: If ``latest`` is not a fork version.
    """
    source = LatestSource.DATABASE if latest is None else LatestSource.OPTION
    if latest is None:
        active = (record for record in records if not record.is_archived)
        newest = max(active, key=_build_number, default=None)
        latest = "" if newest is None else newest.firmware_version
    number = fork_build_number(latest)
    if number is None and source is LatestSource.OPTION:
        raise ValueError(f"{latest!r} is not a fork version")
    nodes = tuple(_compare(record, number) for record in reported if not record.is_archived)
    return FirmwareReport(
        latest=None if number is None else latest,
        latest_source=None if number is None else source,
        nodes=nodes,
        newer_than_latest=tuple(
            node for node in nodes if number is not None and _build_number(node.record) > number
        ),
    )


def _compare(record: NodeRecord, latest: int | None) -> NodeFirmware:
    """Judge one node against the latest fork build number."""
    own = fork_build_number(record.firmware_version)
    return NodeFirmware(
        record=record,
        origin=firmware_origin(record.firmware_version),
        behind=None if own is None or latest is None else own < latest,
    )

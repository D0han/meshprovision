"""What the database and the health history say about two nodes, as the offline plans take it.

Shared by ``mesh remote diff`` and the commands of ``mesh dm`` that plan one. Pure: rows and
histories the command has read go in, the plain facts of
:mod:`meshprovision.remote.plan_types` come out. Like ``cli/remote.py`` it names no transport
and no database write
(``tests/unit/test_readonly_remote_boundary.py``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from meshprovision.db.schema import ManagementMode
from meshprovision.remote.plan_types import (
    AirUtilReading,
    Destination,
    DirectsList,
    Gateway,
    KnownVersion,
    SeedFacts,
    SeedNote,
    SeedTarget,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from meshprovision.db.nodes import NodeRecord
    from meshprovision.health.history import NodeHistory
    from meshprovision.nodeid import NodeId

__all__ = ["air_util_tx", "destination_facts", "gateway_facts", "seed_facts"]


def air_util_tx(history: NodeHistory, *, now: float) -> AirUtilReading | None:
    """Return the newest telemetry point with an ``air_util_tx``; its age is clamped at 0."""
    for point in reversed(history.telemetry):
        if point.air_util_tx is not None:
            return AirUtilReading(point.air_util_tx, max(0.0, now - point.time))
    return None


def destination_facts(
    node: NodeId,
    record: NodeRecord | None,
    public_keys: Mapping[str, bytes],
    reading: AirUtilReading | None,
) -> Destination:
    """Return what is known of the node to ask; ``record`` is ``None`` without a row."""
    if record is None:
        return Destination(label=node.display, found=False)
    return Destination(
        label=node.display,
        found=True,
        archived=record.is_archived,
        template_managed=record.management is ManagementMode.TEMPLATE,
        firmware=record.firmware_version,
        authorized_keys=frozenset(
            public_keys[ref] for ref in record.authorized_admin_keys if ref in public_keys
        ),
        key_recorded=record.public_key_ref in public_keys,
        air_util_tx=reading,
    )


def gateway_facts(
    node: NodeId, record: NodeRecord | None, public_keys: Mapping[str, bytes]
) -> Gateway:
    """Return what is known of the radio that would send; ``record`` as above."""
    if record is None:
        return Gateway(label=node.display, found=False)
    return Gateway(
        label=node.display,
        found=True,
        archived=record.is_archived,
        firmware=record.firmware_version,
        public_key=public_keys.get(record.public_key_ref),
    )


def seed_facts(
    node: NodeId,
    record: NodeRecord | None,
    notes: tuple[SeedNote, ...] | None,
    directs: DirectsList | None,
    *,
    holds: KnownVersion | None = None,
    runs: KnownVersion | None = None,
) -> SeedFacts:
    """Return what is known of the node to receive an image.

    With the transfers noted, the neighbours the sending node last listed, the image that one
    holds and what the receiving node runs.
    """
    if record is None:
        return SeedFacts(SeedTarget(label=node.display, found=False), notes, directs)
    target = SeedTarget(
        label=node.display,
        found=True,
        archived=record.is_archived,
        firmware=record.firmware_version,
        build_env=record.build_env,
    )
    return SeedFacts(target, notes, directs, holds, runs)

"""The pre-flight mesh key check of one device's key, and the fleet key summary. Pure.

**Pre-flight** (:func:`check_device_key`, for ``mesh provision``, ``mesh
admin bootstrap`` and ``mesh adopt``): the device in hand reports its node
id and public key; every stored sighting of that key's digest, in every
stored region, is judged. *Other ids* are ids that are neither the device's
own nor one of our database's (those belong to the database checks and are
listed in :attr:`MeshKeyCheck.fleet_others` only); the device's own
sightings count only as evidence of when it was heard. In order:

1. Nothing stored for any region -> :attr:`MeshVerdict.NO_DATA` (the key
   was **not** checked).
2. No other id holds the key -> :attr:`MeshVerdict.NOT_SEEN` (no finding;
   not proof of clean: only default-channel NodeInfo is visible).
3. The other ids and the device were heard with it at the same time, or
   alternated (:func:`~meshprovision.network.keys.heard_together`) ->
   :attr:`MeshVerdict.CLONE` (critical).
4. Exactly one other id, not key-derived, last heard before the device
   (key-derived, heard) was first heard, within
   :data:`~meshprovision.network.keys.MIGRATION_MAX_GAP_SECONDS` ->
   :attr:`MeshVerdict.MIGRATION` (info: the device's old id before its
   move to firmware 2.8).
5. Another id heard within :data:`ACTIVE_WINDOW_SECONDS` of its region's
   last fetch: :attr:`MeshVerdict.AMBIGUOUS` (warning) when it is the only
   other id, it is not key-derived, the device's id is, and the device was
   not heard (it may be this device before its 2.8 upgrade); else
   :attr:`MeshVerdict.CLONE` (critical: the device in hand reports its own
   id, so a live other id is another device).
6. Otherwise (every other id quiet, never at the same time) ->
   :attr:`MeshVerdict.HANDOVER` (warning).

A public key is public: anyone can advertise it under another id without
the private key, so mesh evidence is never proof of a leaked private key
(see ``docs/security.md``, "Duplicate (cloned) keys").

**Health** (:func:`summarize_fleet`): the fleet findings of each region's
:func:`~meshprovision.network.keys.scan_keys`, counted once across regions.

Only 64-bit key digests cross this module; never a key. This module
imports nothing that reads files or the network (no ``httpx``,
``pathlib``, :mod:`meshprovision.cache` or :mod:`meshprovision.db`);
``tests/unit/test_import_contracts.py`` holds it to that.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from meshprovision.health.history import HOUR_SECONDS
from meshprovision.network.freshness import RegionAge
from meshprovision.network.keys import (
    MIGRATION_MAX_GAP_SECONDS,
    FindingKind,
    KeyFinding,
    KeyScan,
    KeySeen,
    Severity,
    heard_together,
)

__all__ = [
    "ACTIVE_WINDOW_SECONDS",
    "FleetKeySummary",
    "MeshKeyCheck",
    "MeshVerdict",
    "check_device_key",
    "summarize_fleet",
]

ACTIVE_WINDOW_SECONDS: Final[float] = 12.0 * HOUR_SECONDS
"""Another id heard this close to its region's last fetch is still on the air (4x the
3 h NodeInfo default interval)."""


class MeshVerdict(StrEnum):
    """What the stored mesh data says about the device's key (see the module docs)."""

    NO_DATA = "no-data"
    NOT_SEEN = "not-seen"
    MIGRATION = "migration"
    HANDOVER = "handover"
    AMBIGUOUS = "ambiguous"
    CLONE = "clone"


_SEVERITY: Final[Mapping[MeshVerdict, Severity | None]] = {
    MeshVerdict.NO_DATA: None,
    MeshVerdict.NOT_SEEN: None,
    MeshVerdict.MIGRATION: Severity.INFO,
    MeshVerdict.HANDOVER: Severity.WARNING,
    MeshVerdict.AMBIGUOUS: Severity.WARNING,
    MeshVerdict.CLONE: Severity.CRITICAL,
}


@dataclass(frozen=True, slots=True)
class MeshKeyCheck:
    """The pre-flight verdict on one device's key.

    Attributes:
        verdict: What the stored data says.
        severity: How serious it is, ``None`` for no finding.
        digest: The key's 16-digit digest (never the key).
        others: The other ids holding it (not the device's, not ours),
            oldest first.
        fleet_others: Our database's ids holding it (the database checks
            own those).
        first: The earliest sighting on another id, epoch seconds.
        last: The latest sighting on another id, epoch seconds.
        regions: The regions where another id holds it.
        ages: Every region looked at, with its data's age.
    """

    verdict: MeshVerdict
    severity: Severity | None
    digest: str
    others: tuple[str, ...]
    fleet_others: tuple[str, ...]
    first: float | None
    last: float | None
    regions: tuple[str, ...]
    ages: tuple[RegionAge, ...]

    @property
    def compromised(self) -> bool:
        """Whether the key is held by another device at the same time (a clone)."""
        return self.verdict is MeshVerdict.CLONE


@dataclass(frozen=True, slots=True)
class _Holder:
    """One other id's sightings of the key, merged across regions."""

    node: str
    first: float
    last: float
    derived: bool
    active: bool


def check_device_key(
    seen: Mapping[str, Sequence[KeySeen]],
    *,
    node: str,
    digest: str,
    derived: bool,
    fleet: Collection[str],
    ages: Sequence[RegionAge],
    now: float,
) -> MeshKeyCheck:
    """Judge the stored sightings of the device's key (see the module docs).

    Args:
        seen: Each stored region's key sightings.
        node: The device's hex node id.
        digest: Its public key's 16-digit digest.
        derived: Whether its id is the CRC-32 of its key (firmware 2.8).
        fleet: Our database's active hex node ids.
        ages: Every region looked at, with its data's age.
        now: The current time, epoch seconds (the activity reference of a
            region whose fetch time is unknown).

    Returns:
        The verdict.
    """
    fetched = {age.region: age.fetched_at for age in ages}
    matching = [
        (region, entry)
        for region, entries in seen.items()
        for entry in entries
        if entry.digest == digest
    ]
    own = [entry for _, entry in matching if entry.node == node]
    foreign = [
        (region, entry)
        for region, entry in matching
        if entry.node != node and entry.node not in fleet
    ]
    fleet_others = tuple(
        sorted({entry.node for _, entry in matching if entry.node != node and entry.node in fleet})
    )
    holders = _holders(foreign, fetched, now)

    def result(verdict: MeshVerdict) -> MeshKeyCheck:
        return MeshKeyCheck(
            verdict=verdict,
            severity=_SEVERITY[verdict],
            digest=digest,
            others=tuple(holder.node for holder in holders),
            fleet_others=fleet_others,
            first=min((holder.first for holder in holders), default=None),
            last=max((holder.last for holder in holders), default=None),
            regions=tuple(sorted({region for region, _ in foreign})),
            ages=tuple(ages),
        )

    if not any(seen.values()) and all(age.fetched_at is None for age in ages):
        return result(MeshVerdict.NO_DATA)
    if not holders:
        return result(MeshVerdict.NOT_SEEN)
    return result(_verdict(holders, own, [entry for _, entry in foreign], derived=derived))


def _holders(
    foreign: Sequence[tuple[str, KeySeen]], fetched: Mapping[str, float | None], now: float
) -> tuple[_Holder, ...]:
    """Merge each other id's sightings across regions, oldest first."""
    merged: dict[str, _Holder] = {}
    for region, entry in foreign:
        reference = fetched.get(region)
        active = entry.last >= (now if reference is None else reference) - ACTIVE_WINDOW_SECONDS
        known = merged.get(entry.node)
        merged[entry.node] = (
            _Holder(entry.node, entry.first, entry.last, entry.derived, active)
            if known is None
            else _Holder(
                entry.node,
                min(known.first, entry.first),
                max(known.last, entry.last),
                known.derived or entry.derived,
                known.active or active,
            )
        )
    return tuple(sorted(merged.values(), key=lambda holder: (holder.first, holder.node)))


def _verdict(
    holders: Sequence[_Holder],
    own: Sequence[KeySeen],
    foreign: Sequence[KeySeen],
    *,
    derived: bool,
) -> MeshVerdict:
    """Apply rules 3 to 6 of the module docs to a key some other id holds."""
    if heard_together([*foreign, *own]):
        return MeshVerdict.CLONE
    single = holders[0] if len(holders) == 1 else None
    old_id = single is not None and derived and not single.derived
    if old_id and own and single is not None:
        first_own = min(entry.first for entry in own)
        if single.last < first_own and first_own - single.last <= MIGRATION_MAX_GAP_SECONDS:
            return MeshVerdict.MIGRATION
    if any(holder.active for holder in holders):
        return MeshVerdict.AMBIGUOUS if old_id and not own else MeshVerdict.CLONE
    return MeshVerdict.HANDOVER


@dataclass(frozen=True, slots=True)
class FleetKeySummary:
    """The fleet's key findings across regions, for ``mesh health``.

    Attributes:
        our_key_elsewhere: Our database keys advertised by another id
            (migrations are their own kind and not counted).
        clones_with_ours: Clones that involve one of our nodes.
        other_key_on_ours: Our ids advertising a key other than their
            database key.
        critical: Critical fleet findings of any kind.
        findings: Every fleet finding, each once.
        ages: Every region looked at, with its data's age.
        checked: Whether any key data was stored at all.
    """

    our_key_elsewhere: int
    clones_with_ours: int
    other_key_on_ours: int
    critical: int
    findings: tuple[KeyFinding, ...]
    ages: tuple[RegionAge, ...]
    checked: bool


def summarize_fleet(scans: Mapping[str, KeyScan], ages: Sequence[RegionAge]) -> FleetKeySummary:
    """Count the fleet findings of each region's key scan, each finding once.

    Args:
        scans: Each region's key scan.
        ages: Every region looked at, with its data's age.

    Returns:
        The summary.
    """
    findings = tuple(dict.fromkeys(f for scan in scans.values() for f in scan.findings if f.fleet))

    def count(kind: FindingKind) -> int:
        return sum(1 for f in findings if f.kind is kind)

    return FleetKeySummary(
        our_key_elsewhere=count(FindingKind.OUR_KEY_ELSEWHERE),
        clones_with_ours=count(FindingKind.CLONE),
        other_key_on_ours=count(FindingKind.OUR_ID_OTHER_KEY),
        critical=sum(1 for f in findings if f.severity is Severity.CRITICAL),
        findings=findings,
        ages=tuple(ages),
        checked=any(age.fetched_at is not None for age in ages)
        or any(scan.seen for scan in scans.values()),
    )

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

**Renumber candidates** (:func:`key_moves`, for ``mesh db renumber``
without arguments, ``mesh status`` and ``mesh health``): our nodes whose
row the database has not moved yet, though their database key was heard
on its key-derived id. *Confirmed* when the scans call it a *migration*
(our node heard last before the new id first was, at most
:data:`~meshprovision.network.keys.MIGRATION_MAX_GAP_SECONDS` before, in a
region or across regions), *unconfirmed* when our node was not heard at
all or only longer before (a move not yet followed looks exactly like a
clone then).

Only 64-bit key digests cross this module; never a key. This module
imports nothing that reads files or the network (no ``httpx``,
``pathlib``, :mod:`meshprovision.cache` or :mod:`meshprovision.db`);
``tests/unit/test_import_contracts.py`` holds it to that.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Final

from meshprovision.health.history import HOUR_SECONDS
from meshprovision.network.crossregion import cross_region_findings
from meshprovision.network.freshness import RegionAge
from meshprovision.network.keys import (
    MIGRATION_MAX_GAP_SECONDS,
    FindingKind,
    FleetKey,
    KeyFinding,
    KeyScan,
    KeySeen,
    Severity,
    heard_together,
)

__all__ = [
    "ACTIVE_WINDOW_SECONDS",
    "FleetKeySummary",
    "KeyMove",
    "MeshKeyCheck",
    "MeshVerdict",
    "check_device_key",
    "heard_by",
    "key_moves",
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
        moves: Our nodes heard on their firmware 2.8 key-derived id, for
            the renumber hints (see :func:`key_moves`); never counted.
    """

    our_key_elsewhere: int
    clones_with_ours: int
    other_key_on_ours: int
    critical: int
    findings: tuple[KeyFinding, ...]
    ages: tuple[RegionAge, ...]
    checked: bool
    moves: tuple[KeyMove, ...] = ()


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


@dataclass(frozen=True, slots=True)
class KeyMove:
    """One of our nodes heard on the id firmware 2.8 derives from its database key.

    Attributes:
        old: Our row's hex id.
        new: The key-derived hex id heard advertising that key.
        confirmed: Whether the scans call it a migration (our node heard
            last before the new id first was, at most a week before);
            ``False`` when our node was not heard at all, or only longer
            before, which a clone looks like too.
        last_heard: When the new id was last heard with the key, epoch seconds.
        regions: The regions it was heard with the key in, in the order given.
        refused: Why ``mesh db renumber OLD`` would refuse the move (a
            sentence), ``None`` when it would run or was not checked
            (:func:`key_moves` never checks; its callers that read the
            database do).
    """

    old: str
    new: str
    confirmed: bool
    last_heard: float
    regions: tuple[str, ...]
    refused: str | None = None


def key_moves(
    scans: Sequence[tuple[str, KeyScan]], fleet: Collection[FleetKey]
) -> tuple[KeyMove, ...]:
    """Find our nodes heard on their key-derived id that the database has not followed.

    Judged from the scans' own findings (see the module docs), each
    region's and the cross-region ones
    (:func:`~meshprovision.network.crossregion.cross_region_findings`),
    about one of our rows still holding its database key and an id that
    is none of our rows: a *migration* confirms the move; *our key on
    another id* marked ``late`` suggests it, and so does one marked
    ``unheard`` while our node is heard in no region's window, or heard
    there last over :data:`~meshprovision.network.keys.MIGRATION_MAX_GAP_SECONDS`
    before the new id first was (otherwise the pooled scan's finding
    decides); any other
    finding about them (such as *our key
    on another id* with our node heard at the same time or after) rules it
    out.

    Args:
        scans: Each region with data, with its key scan, in display order.
        fleet: Our nodes, with their database keys.

    Returns:
        One move per row and new id, by old id.
    """
    ours = {key.node: key for key in fleet}
    heard = {node for _, scan in scans for node in scan.fleet_seen}
    findings = [finding for _, scan in scans for finding in scan.findings]
    findings.extend(found.finding for found in cross_region_findings(scans, fleet))
    verdicts: dict[tuple[str, str, str], set[_Evidence]] = {}
    for finding in findings:
        evidence = _move_evidence(finding, ours, heard, scans)
        if evidence is not None:
            key = (finding.nodes[0], finding.nodes[1], finding.digest)
            if _heard_since(scans, *key):
                evidence = _Evidence.CONTRADICTED
            verdicts.setdefault(key, set()).add(evidence)
    return tuple(
        _move(scans, old=old, new=new, digest=digest, confirmed=_Evidence.CONFIRMED in found)
        for (old, new, digest), found in sorted(verdicts.items())
        if _Evidence.CONTRADICTED not in found
    )


def heard_by(last_heard: float, day: str) -> bool:
    """Tell whether a sighting is from ``day`` (a UTC ``YYYY-MM-DD``) or before.

    For an id a row's notes say it had until ``day``: such a sighting is
    from before the row left it, so it is no reason to move the row back.

    Args:
        last_heard: When the id was last heard, epoch seconds.
        day: The last day the id was the row's.

    Returns:
        Whether it was not heard after that day.
    """
    return datetime.fromtimestamp(last_heard, tz=UTC).strftime("%Y-%m-%d") <= day


class _Evidence(StrEnum):
    """What one finding says about a row of ours having moved."""

    CONFIRMED = "confirmed"
    UNCONFIRMED = "unconfirmed"
    CONTRADICTED = "contradicted"


_MOVE_IDS: Final[int] = 2
"""A move's finding names two ids: our row's, then the new one."""


def _move_evidence(
    finding: KeyFinding,
    ours: Mapping[str, FleetKey],
    heard: Collection[str],
    scans: Sequence[tuple[str, KeyScan]],
) -> _Evidence | None:
    """Tell what a finding says about our row (its first id) moving to its second id.

    ``None`` when it is about something else: the first id must be our row
    still holding the key, the second none of our rows (a migration the
    database already followed names our id second).
    """
    if len(finding.nodes) != _MOVE_IDS:
        return None
    old, new = finding.nodes
    mine = ours.get(old)
    if mine is None or mine.digest != finding.digest or new in ours:
        return None
    if finding.kind is FindingKind.MIGRATION:
        return _Evidence.CONFIRMED
    if finding.kind is not FindingKind.OUR_KEY_ELSEWHERE:
        return _Evidence.CONTRADICTED
    if finding.late:
        # Heard here only long before; key_moves checks the other regions.
        return _Evidence.UNCONFIRMED
    if not finding.unheard:
        return _Evidence.CONTRADICTED
    if old not in heard:
        return _Evidence.UNCONFIRMED
    # Unheard in this region but heard in another: the pooled scan decides,
    # unless this finding hid its late one (the same kind, key and ids).
    return _Evidence.UNCONFIRMED if _quiet_before(scans, old, new, finding.digest) else None


def _first_heard(scans: Sequence[tuple[str, KeyScan]], new: str, digest: str) -> float:
    """When ``new`` was first heard with the key, in any region.

    A finding naming ``new`` comes from a region (or the pool of regions)
    whose window heard it with the key, so there always is a sighting.
    """
    return min(
        entry.first
        for _, scan in scans
        for entry in scan.seen
        if entry.node == new and entry.digest == digest
    )


def _quiet_before(scans: Sequence[tuple[str, KeyScan]], old: str, new: str, digest: str) -> bool:
    """Tell whether ``old`` was last heard, in any region, over the gap before ``new`` first was.

    The pooled scan marks such a finding ``late``, but a region that heard
    only ``new`` reports the same finding ``unheard``, which hides the
    pooled one (see
    :func:`~meshprovision.network.crossregion.cross_region_findings`).
    """
    last_ours = max(entry.last for _, scan in scans for entry in scan.seen if entry.node == old)
    return _first_heard(scans, new, digest) - last_ours > MIGRATION_MAX_GAP_SECONDS


def _heard_since(scans: Sequence[tuple[str, KeyScan]], old: str, new: str, digest: str) -> bool:
    """Tell whether ``old`` was heard, in any region, once ``new`` was heard with the key.

    A region's late finding hides the pooled scan's identical one (see
    :func:`~meshprovision.network.crossregion.cross_region_findings`), so
    our node heard later in another region is checked here.
    """
    since = _first_heard(scans, new, digest)
    return any(
        entry.node == old and entry.last >= since for _, scan in scans for entry in scan.seen
    )


def _move(
    scans: Sequence[tuple[str, KeyScan]], *, old: str, new: str, digest: str, confirmed: bool
) -> KeyMove:
    """Build the move, with when and where the new id was heard with the key."""
    heard = [
        (region, entry)
        for region, scan in scans
        for entry in scan.seen
        if entry.node == new and entry.digest == digest
    ]
    return KeyMove(
        old=old,
        new=new,
        confirmed=confirmed,
        last_heard=max((entry.last for _, entry in heard), default=0.0),
        regions=tuple(dict.fromkeys(region for region, _ in heard)),
    )

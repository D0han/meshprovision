"""The cross-region view of the key scan: one key judged over every region at once.

``mesh network keys`` scans each lorastats region on its own, so a key
advertised on ids in two regions (a clone whose copies sit in neighbouring
regions, as with a travelling node) shows up as two smaller findings and
is never named as one. This module pools every region's sightings, runs
the same scan over the pool and keeps the findings that no single region
already reported whole: those whose ids were heard in more than one
region.

A node id heard with the same key in two regions is one node, its
sightings merged (:func:`~meshprovision.network.keys.merge_seen`), so a
node in range of both is never its own clone. Only sightings inside the
regions' windows are pooled, so, unlike a region's own verdict, whether a
key of ours moved (a migration) can depend on ``--days`` here. Pure: no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from meshprovision.network.keys import (
    FindingKind,
    KeyFinding,
    KeySeen,
    Severity,
    merge_seen,
    scan_keys,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping, Sequence

    from meshprovision.network.keys import FleetKey, KeyScan

__all__ = ["CrossRegionFinding", "cross_region_findings"]

_FROM_THE_START: Final[float] = 0.0
"""Every sighting handed in is already inside its region's window."""

_RANK: Final[dict[Severity, int]] = {
    Severity.CRITICAL: 0,
    Severity.WARNING: 1,
    Severity.INFO: 2,
}
"""Severities, the most serious first: a region's finding hides only an as serious pooled one."""


@dataclass(frozen=True, slots=True)
class CrossRegionFinding:
    """A key finding whose ids were heard in more than one region.

    Attributes:
        finding: The finding, judged over every region's sightings.
        regions: For each id of the finding, the regions it was heard with
            the key in (for a key change: with any of its keys), in the
            order the regions were given.
    """

    finding: KeyFinding
    regions: Mapping[str, tuple[str, ...]]


def _same(finding: KeyFinding) -> tuple[str, str, frozenset[str]]:
    """Identify a finding by what it is about, ignoring how it reads.

    The ids are a set: a region and the pool may name the same ids in
    another order (each orders them by first sighting, and merging moves
    a first sighting).
    """
    return (finding.kind.value, finding.digest, frozenset(finding.nodes))


def _where(
    finding: KeyFinding,
    heard_in: Mapping[tuple[str, str], Sequence[str]],
    digests: Mapping[str, Sequence[str]],
    order: Sequence[str],
) -> dict[str, tuple[str, ...]]:
    """Tell, for each id of a finding, the regions it was heard in with the key(s) at issue.

    A key change is about every key the id was heard with, so its regions
    are those of all of them (one key in one region, the next in another
    is the change no single region saw); any other finding is about its
    own key. The regions keep ``order``, the order they were given in.
    """
    where = {}
    for node in finding.nodes:
        keys = digests[node] if finding.kind is FindingKind.KEY_CHANGED else (finding.digest,)
        heard = {region for digest in keys for region in heard_in.get((node, digest), ())}
        where[node] = tuple(region for region in order if region in heard)
    return where


def _reported(scans: Sequence[tuple[str, KeyScan]]) -> dict[tuple[str, str, frozenset[str]], int]:
    """Map each finding the regions reported (see ``_same``) to its most serious rank."""
    reported: dict[tuple[str, str, frozenset[str]], int] = {}
    for _, scan in scans:
        for finding in scan.findings:
            same, rank = _same(finding), _RANK[finding.severity]
            reported[same] = min(rank, reported.get(same, rank))
    return reported


def cross_region_findings(
    scans: Sequence[tuple[str, KeyScan]], fleet: Iterable[FleetKey]
) -> tuple[CrossRegionFinding, ...]:
    """Find what only shows when the regions' key scans are read together.

    Args:
        scans: Each region with data, with its key scan, in display order.
        fleet: Our nodes, with their database keys.

    Returns:
        The findings of the pooled scan that involve ids heard in at least
        two regions and that no single region reported as is (the same
        kind, key and ids, at least as serious), the most serious first.
        Empty with fewer than two regions.
    """
    if len(scans) < 2:
        return ()
    pooled: dict[tuple[str, str], KeySeen] = {}
    heard_in: dict[tuple[str, str], list[str]] = {}
    digests: dict[str, list[str]] = {}
    for region, scan in scans:
        for entry in scan.seen:
            key = (entry.node, entry.digest)
            old = pooled.get(key)
            pooled[key] = entry if old is None else merge_seen(old, entry)
            regions = heard_in.setdefault(key, [])
            if region not in regions:
                regions.append(region)
            if old is None:
                digests.setdefault(entry.node, []).append(entry.digest)
    already = _reported(scans)
    result = []
    for finding in scan_keys(pooled.values(), fleet, start=_FROM_THE_START).findings:
        where = _where(finding, heard_in, digests, [region for region, _ in scans])
        spanned = {region for regions in where.values() for region in regions}
        reported = already.get(_same(finding))
        if len(spanned) < 2 or (reported is not None and reported <= _RANK[finding.severity]):
            continue
        result.append(CrossRegionFinding(finding, where))
    return tuple(result)

"""``RegionRefresher``: bring the regions' traffic stores up to date, within a request budget.

**Which regions.** :func:`select_regions`: the ones asked for, else the
lorastats regions our nodes were last found in (the region memo that
``mesh status`` and ``mesh health`` fill), busiest first, at most
:data:`NETWORK_DEFAULT_MAX_REGIONS`. Never every region: a region's day
of raw packets is about 25 MB.

**Request budget, per region.** At most one ``PacketsRaw`` request per
:data:`NETWORK_REFRESH_INTERVAL_SECONDS` (per
:data:`NETWORK_FORCED_REFRESH_INTERVAL_SECONDS`, the lorastats TTL floor,
when forced), counted from the fetch stored in the region's state (two processes never
fetch a region at once: the one that finds its fetch lock held skips it
and uses the stored data, see
:meth:`~meshprovision.network.store.RegionStore.fetch_lock`), and
always from ``since`` once the region has been fetched, so a refresh
costs about 0.6 MB per hour since the previous one; and one ``Nodes``
request, served from the HTTP cache for at least an hour (see
:class:`~meshprovision.datasources.lorastats_region.LorastatsRegionFeed`).
With ``max_age`` (the pre-flight mesh key check of ``mesh provision``,
``mesh admin bootstrap`` and ``mesh adopt``, and ``mesh health``) a
region is fetched only once its stored data is stale
(:func:`~meshprovision.network.freshness.is_stale`: more than a week
old, or never fetched), and with ``node_lists=False`` no ``Nodes``
request is made at all.
A 429 answer makes the client refuse every further request to
lorastats.pl for its cool-down.

**One failure stops a refresh.** Once a request fails because
lorastats.pl is down or refusing (see
:func:`~meshprovision.datasources.lorastats_failures.is_outage`), no other
request is made in that call: each remaining request is reported as a
failure without being sent. A failure of one answer (a 404, an unusable
or over-large body) does not stop the others.

**Incremental, idempotent.** As for a node's health history
(:mod:`meshprovision.health.refresh`): a region's first refresh sends no
``since`` (it asks for everything lorastats keeps; a too-large answer is
asked again for the last day, then halved: :func:`_narrower_since`); each later one asks from one
hour before the start of the hour of the previous one, but never from more
than a day back (:func:`~meshprovision.network.freshness.catchup_since`:
lorastats keeps about a day, so asking for a longer gap would only stream
an answer up to the size cap; the hours between stay unanswered), and
replaces that hour onwards (see :func:`~meshprovision.network.buckets.merge`). The extra hour
keeps a ``since`` from missing rows where its naive Warsaw time is
ambiguous (the autumn fold hour, which lorastats may read as either pass).
It does not place that hour's rows: a naive time there is always read as
the first (summer time) pass
(:func:`~meshprovision.datasources.models.parse_iso8601`), so once a year
the second pass's rows are counted one UTC hour early and the hour after
looks quieter than it was. The public keys a fetch saw are audited and
recorded as digests (:mod:`meshprovision.network.keystore`) before the
rows are dropped, and before the fetch itself is recorded: when the key
file cannot be written the region is reported as failed and its fetch
left unrecorded, so it stays stale and the next run asks the same
window again instead of a clone going unseen until the data is a week
old. The raw rows are dropped as soon as they are
summarized; regions are refreshed one at a time, so at most one region's
answer is in memory.
"""

from __future__ import annotations

import logging
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

from meshprovision.datasources.lorastats import LORASTATS_MIN_TTL_SECONDS, validate_regions
from meshprovision.datasources.lorastats_failures import outage_error
from meshprovision.errors import DataSourceError, ResponseTooLargeError, SettingsError
from meshprovision.health.history import HOUR_SECONDS, floor_hour
from meshprovision.health.packets import FUTURE_SKEW_SECONDS
from meshprovision.health.refresh import SINCE_MARGIN_SECONDS
from meshprovision.network.buckets import summarize
from meshprovision.network.freshness import catchup_since, is_stale
from meshprovision.network.keys import observe
from meshprovision.network.rawpackets import parse_raw

if TYPE_CHECKING:
    from contextlib import AbstractContextManager

    from meshprovision.datasources.lorastats_region import LorastatsRegionFeed
    from meshprovision.datasources.models import NodeObservation
    from meshprovision.network.keystore import KeyStore
    from meshprovision.network.store import RegionState, RegionStore

__all__ = [
    "NETWORK_DEFAULT_MAX_REGIONS",
    "NETWORK_FORCED_REFRESH_INTERVAL_SECONDS",
    "NETWORK_REFRESH_INTERVAL_SECONDS",
    "NetworkRefresh",
    "RegionFailure",
    "RegionRefresher",
    "select_regions",
]

_logger = logging.getLogger(__name__)

NETWORK_REFRESH_INTERVAL_SECONDS: Final[float] = 900.0
"""A region's raw packets are fetched at most once per this (15 minutes)."""

NETWORK_FORCED_REFRESH_INTERVAL_SECONDS: Final[float] = LORASTATS_MIN_TTL_SECONDS
"""When forced, at most once per this (lorastats' 60 s TTL floor)."""

NETWORK_DEFAULT_MAX_REGIONS: Final[int] = 4
"""The most regions looked at when none is asked for."""

_FIRST_NARROWED_SPAN_SECONDS: Final[float] = 24 * HOUR_SECONDS
"""The window a first refresh retries with when asking for everything was too large."""


@dataclass(frozen=True, slots=True)
class RegionFailure:
    """A region whose refresh failed.

    Attributes:
        region: The region.
        message: The error's message.
        hint: The error's hint, when it has one.
    """

    region: str
    message: str
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class NetworkRefresh:
    """What one :meth:`RegionRefresher.refresh` call did.

    Attributes:
        refreshed: The regions whose raw packets were fetched.
        failures: Every failed (or, after an outage, unsent) request.
        nodes: Each region's node list, for the regions it could be had for.
        skipped_rows: Raw rows that could not be used.
        busy: The regions whose raw packets were due but not fetched
            because another process was fetching them at that moment; they
            are shown from whatever is stored.
    """

    refreshed: tuple[str, ...] = ()
    failures: tuple[RegionFailure, ...] = ()
    nodes: Mapping[str, tuple[NodeObservation, ...]] = field(
        default_factory=lambda: MappingProxyType({})
    )
    skipped_rows: int = 0
    busy: tuple[str, ...] = ()


def select_regions(asked: Sequence[str], fleet: Iterable[str | None]) -> tuple[str, ...]:
    """Choose the regions to look at.

    Args:
        asked: The regions asked for (``--region``), possibly none.
        fleet: The lorastats region each of our active nodes was last
            found in, ``None`` where none is known; empty when there are
            no active nodes.

    Returns:
        The validated regions asked for, else our nodes' valid regions,
        the region of most nodes first (ties: the first seen), at most
        :data:`NETWORK_DEFAULT_MAX_REGIONS`.

    Raises:
        meshprovision.errors.SettingsError: If a region asked for is
            malformed or there are too many, or none is asked for and
            there are no active nodes or none of their regions is known.
    """
    if asked:
        return validate_regions(asked)
    remembered = tuple(fleet)
    if not remembered:
        raise SettingsError(
            "There are no active nodes in the database, so there is no region to look at.",
            hint="Adopt or provision a node first, or pass --region.",
        )
    counts = Counter(region for region in remembered if region is not None and _valid(region))
    if not counts:
        raise SettingsError(
            "No lorastats region is known for any of our nodes.",
            hint="Run `mesh status` once to find their regions, or pass --region.",
        )
    return tuple(region for region, _ in counts.most_common(NETWORK_DEFAULT_MAX_REGIONS))


def _valid(region: str) -> bool:
    """Tell whether a remembered region is well-formed (and already normalized)."""
    try:
        return validate_regions((region,)) == (region,)
    except SettingsError:
        return False


class RegionRefresher:
    """Refreshes region stores through one :class:`~meshprovision.network.store.RegionStore`."""

    def __init__(
        self,
        store: RegionStore,
        feed: LorastatsRegionFeed,
        *,
        keys: KeyStore,
        known_bad: Collection[bytes],
        force: bool = False,
        max_age: float | None = None,
        node_lists: bool = True,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Initialize the refresher.

        Args:
            store: Where the regions' traffic is kept.
            feed: What fetches the rows and node lists.
            keys: Where the keys each fetch saw advertised are kept.
            known_bad: The known-bad key blocklist, for the audit of
                every key seen (while it is still in memory).
            force: Fetch once per :data:`NETWORK_FORCED_REFRESH_INTERVAL_SECONDS`
                instead of :data:`NETWORK_REFRESH_INTERVAL_SECONDS`.
            max_age: Fetch a region only when its stored data is stale by
                :func:`~meshprovision.network.freshness.is_stale` with this
                age, instead of after the interval.
            node_lists: Ask each region's node list (``Nodes``); without
                it only raw packets are asked.
            clock: Callable returning the current unix epoch seconds.

        Raises:
            ValueError: If both ``force`` and ``max_age`` are given.
        """
        if force and max_age is not None:
            raise ValueError("force and max_age cannot both be set")
        self._store = store
        self._feed = feed
        self._keys = keys
        self._known_bad = known_bad
        self._force = force
        self._max_age = max_age
        self._steps: tuple[str, ...] = ("raw", "nodes") if node_lists else ("raw",)
        self._clock = clock

    def refresh(self, regions: Sequence[str]) -> NetworkRefresh:
        """Refresh every due region and get each region's node list.

        Args:
            regions: The validated regions, in the order to ask them.

        Returns:
            What was done.
        """
        refreshed: list[str] = []
        failures: list[RegionFailure] = []
        nodes: dict[str, tuple[NodeObservation, ...]] = {}
        busy: list[str] = []
        down: DataSourceError | None = None
        skipped = 0
        for region in regions:
            for step in self._steps:
                if step == "raw" and not self._due(self._store.state(region)):
                    continue
                if down is not None:
                    failures.append(RegionFailure(region, down.message))
                    continue
                with self._lock(region, step) as fetching_elsewhere:
                    if fetching_elsewhere:
                        busy.append(region)
                        continue
                    # Read again under the lock: another process may have
                    # recorded its fetch since.
                    if step == "raw" and not self._due(self._store.state(region)):
                        continue
                    if step == "raw" and not self._store.can_record(region):
                        failures.append(self._unrecordable(region))
                        continue
                    try:
                        if step == "raw":
                            skipped += self._fetch(region)
                            refreshed.append(region)
                        else:
                            nodes[region] = self._feed.nodes(region)
                    except _NotRecordedError as exc:
                        failures.append(self._unrecorded(region, exc.what))
                    except DataSourceError as exc:
                        failures.append(RegionFailure(region, exc.message, exc.hint))
                        down = _tripped(exc, region)
        return NetworkRefresh(
            refreshed=tuple(refreshed),
            failures=tuple(failures),
            nodes=MappingProxyType(nodes),
            skipped_rows=skipped,
            busy=tuple(busy),
        )

    def _lock(self, region: str, step: str) -> AbstractContextManager[bool]:
        """Hold ``region``'s fetch lock for its raw step; the node list needs none.

        Returns:
            A context manager yielding whether another process is fetching
            ``region``'s raw packets now (see
            :meth:`~meshprovision.network.store.RegionStore.fetch_lock`).
        """
        return self._store.fetch_lock(region) if step == "raw" else nullcontext(False)

    def _unrecordable(self, region: str) -> RegionFailure:
        """Report a region whose raw packets were not fetched: its fetch could not be recorded.

        Fetching anyway would leave no record for the request budget, so
        every later run would ask lorastats for the whole day (about
        25 MB) again; the stored data is used instead.
        """
        return RegionFailure(
            region,
            f"Could not write to {self._store.path_for(region)}; raw packets were not fetched, "
            "since without a recorded fetch every run would download the whole day again.",
            hint="Check that the cache directory (MESHPROVISION_CACHE_DIR) is writable "
            "and has free space.",
        )

    def _unrecorded(self, region: str, what: str) -> RegionFailure:
        """Report a region whose fetched key sightings or traffic could not be written."""
        return RegionFailure(
            region,
            f"Could not write the {what} to {self._store.path_for(region)}; the fetch was "
            "not recorded, so the next run asks for it again.",
            hint="Check that the cache directory (MESHPROVISION_CACHE_DIR) is writable "
            "and has free space.",
        )

    def _due(self, state: RegionState) -> bool:
        """Tell whether a region with this state may be fetched now."""
        now = self._clock()
        if self._max_age is not None:
            return is_stale(state.fetched_at, now=now, max_age=self._max_age)
        interval = (
            NETWORK_FORCED_REFRESH_INTERVAL_SECONDS
            if self._force
            else NETWORK_REFRESH_INTERVAL_SECONDS
        )
        last = state.fetched_at
        return last is None or last > now + FUTURE_SKEW_SECONDS or now - last >= interval

    def _fetch(self, region: str) -> int:
        """Fetch a region's raw packets since its previous fetch and store them.

        Returns:
            How many rows could not be used.

        Raises:
            meshprovision.errors.DataSourceError: If the request fails.
            _NotRecordedError: If the key sightings or the traffic could
                not be written; the fetch is then not recorded either.
        """
        now = self._clock()
        previous = self._store.state(region).fetched_at
        since = catchup_since(previous, now=now)
        rows: list[Any] | None = None
        while rows is None:
            asked = None if since is None else since - SINCE_MARGIN_SECONDS
            try:
                rows = self._feed.raw(region, since=asked)
            except ResponseTooLargeError:
                since = _narrower_since(since, now)
                if since is None:
                    raise
                _logger.warning(
                    "lorastats: %s raw packets too large, asking only from the last %d h",
                    region,
                    round((now - since) / HOUR_SECONDS),
                )
        parsed = parse_raw(rows, now=now)
        hours = summarize(parsed, since=since, fetched_at=now)
        # Keys first: a fetch recorded without its keys would read as fresh
        # for a week with its sightings lost.
        if not self._keys.update(region, observe(parsed.keys, self._known_bad)):
            raise _NotRecordedError("key data")
        if not self._store.update(region, hours, fetched_at=now):
            raise _NotRecordedError("traffic data")
        _logger.info(
            "lorastats: %d reception(s) in %s, %d row(s) skipped",
            len(parsed.receptions),
            region,
            parsed.skipped,
        )
        return parsed.skipped


class _NotRecordedError(Exception):
    """Part of a fetch could not be written (see :meth:`RegionRefresher._fetch`).

    Attributes:
        what: The part, as the failure names it.
    """

    def __init__(self, what: str) -> None:
        """Record which part it was.

        Args:
            what: The part, as the failure names it.
        """
        super().__init__(what)
        self.what = what


def _narrower_since(since: int | None, now: float) -> int | None:
    """Return a shorter window start after an answer was too large, or ``None`` to give up.

    Asking for everything retries with the last day (lorastats keeps about
    a day of raw packets, and every refused answer streams up to the size
    cap first); a window (never more than about a day: see
    :func:`~meshprovision.network.freshness.catchup_since`) is halved,
    until it is shorter than the hour the next one would need. The hours
    left out stay unanswered (see
    :func:`~meshprovision.health.history.answered_hours`), so the gap is
    never read as silence.
    """
    span = (
        _FIRST_NARROWED_SPAN_SECONDS
        if since is None
        else min((now - since) / 2, _FIRST_NARROWED_SPAN_SECONDS)
    )
    if since is not None and span < 2 * HOUR_SECONDS:
        return None
    return floor_hour(now - span)


def _tripped(exc: DataSourceError, region: str) -> DataSourceError | None:
    """Return the error to report instead of every later request, when lorastats is failing."""
    return outage_error(exc, region, asked="lorastats region data", others="region", logger=_logger)

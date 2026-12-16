"""Load the stored network key data, refreshing regions more than a week old. Never raises.

The pre-flight mesh key check of ``mesh provision``, ``mesh admin
bootstrap`` and ``mesh adopt``, and ``mesh health``'s key summary, read
the key sightings ``mesh network`` stores
(:mod:`meshprovision.network.keystore`). Like
:mod:`meshprovision.network.maintenance` they must never be in the way:

- **which regions** -- the lorastats regions our nodes were last found in
  (:func:`~meshprovision.network.refresh.select_regions`); every other
  stored region is looked up too (a clone may be heard anywhere), but only
  ours are ever fetched;
- **weekly, at most** -- a region is fetched only when its stored data is
  stale (:func:`~meshprovision.network.freshness.is_stale`: never fetched,
  or more than a week old), through the same
  :class:`~meshprovision.network.refresh.RegionRefresher` ``mesh network``
  uses (its fetch lock, outage stop, size caps and the one-day catch-up
  bound; a never-fetched region's first request has no ``since`` and asks
  for everything lorastats keeps), raw packets only (no node list);
- **lazy client** -- the HTTP client is built only when a fetch is due, so
  a run without ``MESHPROVISION_CONTACT`` or with ``--no-fetch`` makes no
  request at all;
- **never in the way** -- every failure (no region known, no contact, an
  outage, another process fetching, an unexpected error) keeps the stored
  data and adds a visible, terminal-safe note; every region of ours still
  stale after the attempt (every stored region, when none is ours) gets a
  note saying how old its data is and why.
  ``KeyboardInterrupt`` and ``SystemExit`` are not caught.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from meshprovision.datasources.lorastats_region import LorastatsRegionFeed
from meshprovision.errors import MissingContactError, SettingsError
from meshprovision.network.freshness import KEY_DATA_MAX_AGE_SECONDS, RegionAge, region_ages
from meshprovision.network.keystore import KeyStore
from meshprovision.network.refresh import NetworkRefresh, RegionRefresher, select_regions
from meshprovision.network.render_keycheck import stale_note
from meshprovision.network.store import RegionStore
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from contextlib import AbstractContextManager
    from pathlib import Path

    from meshprovision.cache.http import CachedHTTPClient
    from meshprovision.datasources.region_memo import RegionMemo
    from meshprovision.network.keys import KeySeen
    from meshprovision.nodeid import NodeId

__all__ = ["KeyData", "load_key_data"]

_logger = logging.getLogger(__name__)

_NO_REGION_NOTE = (
    "no lorastats region is known for our nodes (run `mesh status` once): key data not refreshed"
)
_NO_FLEET_NOTE = (
    "no active node is in the database, so no lorastats region is ours: key data not refreshed"
)
_NO_CONTACT_NOTE = "MESHPROVISION_CONTACT is not set: key data not refreshed"


@dataclass(frozen=True, slots=True)
class KeyData:
    """The stored key data, after any refresh.

    Attributes:
        seen: Each stored region's key sightings (our regions first).
        ages: Each of those regions' data age, after any fetch.
        refresh: What the refresh did, ``None`` when nothing was asked.
        notes: Terminal-safe notes for the operator (stale data, failures).
    """

    seen: Mapping[str, tuple[KeySeen, ...]] = field(default_factory=lambda: MappingProxyType({}))
    ages: tuple[RegionAge, ...] = ()
    refresh: NetworkRefresh | None = None
    notes: tuple[str, ...] = ()


def load_key_data(
    directory: Path,
    *,
    fleet: Iterable[NodeId],
    memo: RegionMemo,
    fetch: bool,
    client: Callable[[], AbstractContextManager[CachedHTTPClient]] | None,
    known_bad: Collection[bytes],
    clock: Callable[[], float] = time.time,
    feed: Callable[[CachedHTTPClient], LorastatsRegionFeed] = LorastatsRegionFeed,
    announce: Callable[[tuple[RegionAge, ...]], None] | None = None,
) -> KeyData:
    """Load the stored key data, first refreshing our stale regions when allowed.

    Args:
        directory: The trusted network store directory
            (``cache_dir /`` :data:`~meshprovision.network.store.NETWORK_DIRNAME`).
        fleet: Our database's active nodes (their regions are ours).
        memo: The lorastats region memo.
        fetch: Whether a stale region may be fetched (``False``: ``--no-fetch``).
        client: Builds the HTTP client, called only when a fetch is due;
            ``None`` never fetches.
        known_bad: The known-bad key blocklist, for the audit of new keys.
        clock: Callable returning the current unix epoch seconds.
        feed: Builds the lorastats feed from the client (tests replace it).
        announce: Told the stale regions just before they are fetched.

    Returns:
        The key data; on any failure, what is stored, with a note.
    """
    notes: list[str] = []
    try:
        return _load(
            directory,
            fleet=fleet,
            memo=memo,
            fetch=fetch,
            client=client,
            known_bad=known_bad,
            clock=clock,
            feed=feed,
            announce=announce,
            notes=notes,
        )
    except Exception as exc:  # the key data must never break the command using it
        _logger.debug("key data not loaded: %s", exc, exc_info=True)
        return KeyData(notes=(*notes, _unexpected(exc)))


def _unexpected(exc: Exception) -> str:
    """Describe an unexpected failure in one terminal-safe note."""
    return f"key data not refreshed: unexpected error ({terminal_safe(str(exc))})"


def _load(
    directory: Path,
    *,
    fleet: Iterable[NodeId],
    memo: RegionMemo,
    fetch: bool,
    client: Callable[[], AbstractContextManager[CachedHTTPClient]] | None,
    known_bad: Collection[bytes],
    clock: Callable[[], float],
    feed: Callable[[CachedHTTPClient], LorastatsRegionFeed],
    announce: Callable[[tuple[RegionAge, ...]], None] | None,
    notes: list[str],
) -> KeyData:
    """Do :func:`load_key_data`'s work, adding notes to ``notes`` as it goes."""
    store = RegionStore(directory, clock=clock)
    keys = KeyStore(directory, clock=clock)
    members = tuple(fleet)
    try:
        selected = select_regions((), (memo.region_for(node) for node in members))
    except SettingsError:
        selected = ()
        notes.append(_NO_REGION_NOTE if members else _NO_FLEET_NOTE)
    before = region_ages({r: store.state(r).fetched_at for r in selected}, now=clock())
    stale = tuple(age for age in before if age.stale)
    why: dict[str, str] = {}
    refresh = None
    if stale and not fetch:
        why = dict.fromkeys((age.region for age in stale), "--no-fetch")
    elif stale and client is None:
        why = dict.fromkeys((age.region for age in stale), "not fetched")
    elif stale and client is not None:
        if announce is not None:
            announce(stale)
        refresh = _refresh(
            store,
            keys,
            stale,
            client,
            known_bad=known_bad,
            clock=clock,
            feed=feed,
            notes=notes,
            why=why,
        )
    now = clock()
    regions = (*selected, *(r for r in store.regions() if r not in selected))
    ages = region_ages({r: store.state(r).fetched_at for r in regions}, now=now)
    notes.extend(
        stale_note(age.region, age.fetched_at, why.get(age.region, "not fetched"), now=now)
        for age in ages
        # Without a region of ours, the stored ones are all the check has.
        if age.stale and (age.region in selected or not selected)
    )
    seen = {region: keys.load(region) for region in regions}
    return KeyData(seen=MappingProxyType(seen), ages=ages, refresh=refresh, notes=tuple(notes))


def _refresh(
    store: RegionStore,
    keys: KeyStore,
    stale: Sequence[RegionAge],
    client: Callable[[], AbstractContextManager[CachedHTTPClient]],
    *,
    known_bad: Collection[bytes],
    clock: Callable[[], float],
    feed: Callable[[CachedHTTPClient], LorastatsRegionFeed],
    notes: list[str],
    why: dict[str, str],
) -> NetworkRefresh | None:
    """Fetch the stale regions' raw packets; record why any was not, in ``why`` and ``notes``."""
    regions = tuple(age.region for age in stale)
    try:
        with client() as http:
            refresher = RegionRefresher(
                store,
                feed(http),
                keys=keys,
                known_bad=known_bad,
                max_age=KEY_DATA_MAX_AGE_SECONDS,
                node_lists=False,
                clock=clock,
            )
            refresh = refresher.refresh(regions)
    except MissingContactError:
        why.update(dict.fromkeys(regions, "no contact"))
        notes.append(_NO_CONTACT_NOTE)
        return None
    except SettingsError as exc:
        why.update(dict.fromkeys(regions, "not fetched"))
        notes.append(f"key data not refreshed: {terminal_safe(exc.message)}")
        return None
    except Exception as exc:  # never break the command: keep what is stored
        _logger.debug("key data refresh failed: %s", exc, exc_info=True)
        why.update(dict.fromkeys(regions, "fetch failed"))
        notes.append(_unexpected(exc))
        return None
    for failure in refresh.failures:
        why[failure.region] = "fetch failed"
        notes.append(
            f"{terminal_safe(failure.region)}: key data not refreshed: "
            f"{terminal_safe(failure.message)}"
        )
    for region in refresh.busy:
        why[region] = "another process is fetching it"
    return refresh

"""The stored network key data, scanned: ``mesh health``'s fleet key summary and the renumber hints.

Never raises.

**Fleet key summary** (:func:`fleet_key_summary`): our regions' key data
is refreshed only when more than a week old (never with ``--no-fetch``;
see :mod:`meshprovision.network.keydata`), then each stored region is
scanned over the same 30-day window as ``mesh network keys``
(:data:`~meshprovision.network.report.DEFAULT_KEYS_DAYS`, not health's
``--days``), so the counts agree with it, and only the fleet's findings
are summed (:func:`~meshprovision.network.keycheck.summarize_fleet`).

**Renumber hints** (:func:`stored_key_moves`, for ``mesh db renumber``
without arguments and ``mesh status``): the same scans over what is
stored, never fetched, read for our nodes heard on their firmware 2.8
key-derived id (:func:`~meshprovision.network.keycheck.key_moves`).

Strictly read-only toward the database: the only files written are the
network stores in the trusted cache directory (and none by the renumber
hints). Every failure is a note; neither ever changes a command's exit
code.
"""

from __future__ import annotations

import dataclasses
import logging
from contextlib import nullcontext
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING

from meshprovision.cache.http import check_cache_root
from meshprovision.crypto.known_bad_keys import load_known_bad_keys
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.errors import SettingsError
from meshprovision.health.history import DAY_SECONDS
from meshprovision.network.keycheck import FleetKeySummary, KeyMove, key_moves, summarize_fleet
from meshprovision.network.keydata import KeyData, load_key_data
from meshprovision.network.keys import KeyScan, scan_keys
from meshprovision.network.report import DEFAULT_KEYS_DAYS, FleetNode, load_fleet
from meshprovision.network.store import NETWORK_DIRNAME
from meshprovision.nodeid import NodeId
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from contextlib import AbstractContextManager

    from meshprovision.cache.http import CachedHTTPClient
    from meshprovision.config.settings import Settings
    from meshprovision.network.freshness import RegionAge

__all__ = ["StoredMoves", "fleet_key_summary", "stored_key_moves"]

_logger = logging.getLogger(__name__)


def fleet_key_summary(
    settings: Settings,
    *,
    active: Iterable[NodeId],
    fetch: bool,
    client: CachedHTTPClient,
    now: float,
) -> tuple[FleetKeySummary | None, tuple[str, ...]]:
    """Sum up the fleet's key findings, refreshing our stale regions when allowed.

    Args:
        settings: The run's settings (database, cache directory).
        active: Our database's active nodes (their regions are refreshed).
        fetch: Whether a region more than a week old may be fetched.
        client: The run's HTTP client; used as is and not closed.
        now: The current time, epoch seconds.

    Returns:
        The summary (``None`` when it could not be made) and the notes for
        the operator.
    """
    try:
        _check_cache(settings)
    except SettingsError as exc:
        return None, (f"Key summary skipped: {terminal_safe(exc.message)}",)
    try:
        data, fleet, scans = _scanned(
            settings,
            active=active,
            fetch=fetch,
            client=lambda: nullcontext(client),
            now=now,
        )
    except Exception as exc:  # the summary must never break `mesh health`
        _logger.debug("no key summary: %s", exc, exc_info=True)
        return None, (f"Key summary not available: unexpected error ({terminal_safe(str(exc))})",)
    moves = key_moves(tuple(scans.items()), [member.key for member in fleet])
    return dataclasses.replace(summarize_fleet(scans, data.ages), moves=moves), data.notes


@dataclass(frozen=True, slots=True)
class StoredMoves:
    """Our nodes the stored key data hears on their key-derived id (see the module docs).

    Attributes:
        moves: The moves, by old id.
        names: Each of our active nodes' short name, terminal-safe, by hex id.
        ages: Every stored region looked at, with its data's age.
        checked: Whether any key data is stored at all (a region fetched, or
            a sighting kept).
        error: Why nothing could be read (a terminal-safe sentence), else ``None``.
    """

    moves: tuple[KeyMove, ...] = ()
    names: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    ages: tuple[RegionAge, ...] = ()
    checked: bool = False
    error: str | None = None


def stored_key_moves(settings: Settings, *, now: float) -> StoredMoves:
    """Read the stored key data for our nodes heard on their key-derived id. Offline.

    Nothing is fetched and nothing is written.

    Args:
        settings: The run's settings (database, cache directory).
        now: The current time, epoch seconds.

    Returns:
        The moves, or none with :attr:`StoredMoves.error` set when the
        cache directory or the database could not be read.
    """
    try:
        _check_cache(settings)
        data, fleet, scans = _scanned(settings, active=None, fetch=False, client=None, now=now)
    except SettingsError as exc:
        return StoredMoves(error=terminal_safe(exc.message))
    except Exception as exc:  # a hint must never break the command showing it
        _logger.debug("no renumber hints: %s", exc, exc_info=True)
        return StoredMoves(error=f"unexpected error ({terminal_safe(str(exc))})")
    return StoredMoves(
        moves=key_moves(tuple(scans.items()), [member.key for member in fleet]),
        names=MappingProxyType({member.node: member.short_name for member in fleet}),
        ages=data.ages,
        checked=any(age.fetched_at is not None for age in data.ages) or any(data.seen.values()),
    )


def _check_cache(settings: Settings) -> None:
    """Raise :class:`SettingsError` unless the cache directory is set and trusted."""
    check_cache_root(settings.require_cache_dir())


def _scanned(
    settings: Settings,
    *,
    active: Iterable[NodeId] | None,
    fetch: bool,
    client: Callable[[], AbstractContextManager[CachedHTTPClient]] | None,
    now: float,
) -> tuple[KeyData, tuple[FleetNode, ...], dict[str, KeyScan]]:
    """Load the key data (refreshing as allowed) and scan each stored region.

    ``active`` ``None`` takes our active nodes from the database.
    """
    cache_dir = settings.require_cache_dir()
    fleet = load_fleet(settings.db_path)
    members = active if active is not None else tuple(NodeId.from_hex(m.node) for m in fleet)
    data = load_key_data(
        cache_dir / NETWORK_DIRNAME,
        fleet=members,
        memo=RegionMemo(cache_dir / REGION_MEMO_FILENAME),
        fetch=fetch,
        client=client,
        # The blocklist only audits keys a refresh fetches; no client, no refresh.
        known_bad=() if client is None else load_known_bad_keys(db_path=settings.db_path),
    )
    start = now - DEFAULT_KEYS_DAYS * DAY_SECONDS
    scans = {
        region: scan_keys(seen, (member.key for member in fleet), start=start)
        for region, seen in data.seen.items()
    }
    return data, fleet, scans

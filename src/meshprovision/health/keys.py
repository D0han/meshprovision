"""``mesh health``'s fleet key summary: the stored network key data, scanned. Never raises.

Our regions' key data is refreshed only when more than a week old (never
with ``--no-fetch``; see :mod:`meshprovision.network.keydata`), then each
stored region is scanned over the same 30-day window as ``mesh network
keys`` (:data:`~meshprovision.network.report.DEFAULT_KEYS_DAYS`, not
health's ``--days``), so the counts agree with it, and only the fleet's
findings are summed (:func:`~meshprovision.network.keycheck.summarize_fleet`).

Strictly read-only toward the database: the only files written are the
network stores in the trusted cache directory. Every failure is a note;
the summary never changes ``mesh health``'s exit code.
"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from typing import TYPE_CHECKING

from meshprovision.cache.http import check_cache_root
from meshprovision.crypto.known_bad_keys import load_known_bad_keys
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.errors import SettingsError
from meshprovision.health.history import DAY_SECONDS
from meshprovision.network.keycheck import FleetKeySummary, summarize_fleet
from meshprovision.network.keydata import load_key_data
from meshprovision.network.keys import scan_keys
from meshprovision.network.report import DEFAULT_KEYS_DAYS, load_fleet
from meshprovision.network.store import NETWORK_DIRNAME
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from collections.abc import Iterable

    from meshprovision.cache.http import CachedHTTPClient
    from meshprovision.config.settings import Settings
    from meshprovision.nodeid import NodeId

__all__ = ["fleet_key_summary"]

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
        cache_dir = settings.require_cache_dir()
        check_cache_root(cache_dir)
    except SettingsError as exc:
        return None, (f"Key summary skipped: {terminal_safe(exc.message)}",)
    try:
        data = load_key_data(
            cache_dir / NETWORK_DIRNAME,
            fleet=active,
            memo=RegionMemo(cache_dir / REGION_MEMO_FILENAME),
            fetch=fetch,
            client=lambda: nullcontext(client),
            known_bad=load_known_bad_keys(db_path=settings.db_path),
        )
        fleet = load_fleet(settings.db_path)
        start = now - DEFAULT_KEYS_DAYS * DAY_SECONDS
        scans = {
            region: scan_keys(seen, (member.key for member in fleet), start=start)
            for region, seen in data.seen.items()
        }
    except Exception as exc:  # the summary must never break `mesh health`
        _logger.debug("no key summary: %s", exc, exc_info=True)
        return None, (f"Key summary not available: unexpected error ({terminal_safe(str(exc))})",)
    return summarize_fleet(scans, data.ages), data.notes

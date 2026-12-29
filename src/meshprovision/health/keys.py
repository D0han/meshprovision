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
key-derived id (:func:`~meshprovision.network.keycheck.key_moves`). Each
move, there and in the fleet key summary, is checked with the guards
``mesh db renumber OLD`` applies (:func:`renumber_refusal`, on the
database already loaded for the fleet), so a hint never names a command
that would be refused. A move back to an id the row's notes say it had,
not heard since the day it left it, is dropped: after ``mesh db renumber
OLD NEW --force`` the stored sightings of OLD are from before the move.

Strictly read-only toward the database: the only files written are the
network stores in the trusted cache directory (and none by the renumber
hints, which do not create a missing cache directory either; nor does
the summary without fetching). Every failure is a note; neither ever changes a command's exit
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
from meshprovision.db import pending_keys
from meshprovision.db.keys import KeyRepository
from meshprovision.db.nodes import NodeRepository
from meshprovision.db.ods import OdsDatabase
from meshprovision.db.renumber import check_renumber, derive_new_id, former_ids
from meshprovision.errors import DbError, SettingsError
from meshprovision.health.history import DAY_SECONDS
from meshprovision.network.keycheck import (
    FleetKeySummary,
    KeyMove,
    heard_by,
    key_moves,
    summarize_fleet,
)
from meshprovision.network.keydata import KeyData, load_key_data
from meshprovision.network.keys import KeyScan, scan_keys
from meshprovision.network.report import DEFAULT_KEYS_DAYS, FleetNode, fleet_of
from meshprovision.network.store import NETWORK_DIRNAME
from meshprovision.nodeid import NodeId
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from contextlib import AbstractContextManager
    from pathlib import Path

    from meshprovision.cache.http import CachedHTTPClient
    from meshprovision.config.settings import Settings
    from meshprovision.network.freshness import RegionAge

__all__ = [
    "StoredMoves",
    "fleet_key_summary",
    "heard_with_other_key",
    "renumber_refusal",
    "stored_key_moves",
]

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
        _check_cache(settings, create=fetch)
    except SettingsError as exc:
        return None, (f"Key summary skipped: {terminal_safe(exc.message)}",)
    try:
        data, fleet, scans, db = _scanned(
            settings,
            active=active,
            fetch=fetch,
            client=lambda: nullcontext(client),
            now=now,
        )
        moves = _guarded(key_moves(tuple(scans.items()), [m.key for m in fleet]), db, settings)
    except Exception as exc:  # the summary must never break `mesh health`
        _logger.debug("no key summary: %s", exc, exc_info=True)
        return None, (f"Key summary not available: unexpected error ({terminal_safe(str(exc))})",)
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
        _check_cache(settings, create=False)
        data, fleet, scans, db = _scanned(settings, active=None, fetch=False, client=None, now=now)
        moves = _guarded(key_moves(tuple(scans.items()), [m.key for m in fleet]), db, settings)
    except SettingsError as exc:
        return StoredMoves(error=terminal_safe(exc.message))
    except Exception as exc:  # a hint must never break the command showing it
        _logger.debug("no renumber hints: %s", exc, exc_info=True)
        return StoredMoves(error=f"unexpected error ({terminal_safe(str(exc))})")
    return StoredMoves(
        moves=moves,
        names=MappingProxyType({member.node: member.short_name for member in fleet}),
        ages=data.ages,
        checked=any(age.fetched_at is not None for age in data.ages) or any(data.seen.values()),
    )


def heard_with_other_key(settings: Settings, *, now: float) -> Mapping[str, float]:
    """Read which of our nodes the stored key data last heard with a key that is not theirs.

    Offline and never raising: unreadable key data names no node.

    Args:
        settings: The run's settings (database, cache directory).
        now: The current time, epoch seconds.

    Returns:
        When each one was last heard so, epoch seconds, by hex id. A node without a recorded
        key is never among them.
    """
    try:
        _check_cache(settings, create=False)
        _, fleet, scans, _ = _scanned(settings, active=None, fetch=False, client=None, now=now)
    except Exception as exc:  # only a further check: the command goes on without it
        _logger.debug("no check for other keys: %s", exc, exc_info=True)
        return {}
    ours = {member.node: member.key.digest for member in fleet if member.key.digest is not None}
    latest: dict[str, tuple[float, str]] = {}
    for scan in scans.values():
        for seen in scan.seen:
            if seen.node in ours:
                heard = (seen.last, seen.digest)
                latest[seen.node] = max(heard, latest.get(seen.node, heard))
    return {node: last for node, (last, digest) in latest.items() if digest != ours[node]}


def renumber_refusal(
    nodes: NodeRepository, keys: KeyRepository, db_path: Path, move: KeyMove
) -> str | None:
    """Tell why ``mesh db renumber OLD`` would refuse ``move``, ``None`` when it would run.

    The same guards, in the same order (the id derived from the recorded
    key or pending keypair, then
    :func:`~meshprovision.db.renumber.check_renumber`), without ``--force``.
    A damaged pending keypair is logged at ``DEBUG`` only (read as none,
    as the command reads it, which warns about it).

    Args:
        nodes: The node repository.
        keys: The key repository.
        db_path: The database's path (for the pending keypairs).
        move: The move.

    Returns:
        The refusal's message, or ``None``.
    """
    old, new = NodeId.from_hex(move.old), NodeId.from_hex(move.new)
    pending = pending_keys.load_pending(db_path, old, log_level=logging.DEBUG)
    pending_public = pending.public if pending is not None else None
    try:
        derived = derive_new_id(nodes, keys, old=old, pending_public=pending_public)
        if derived.new != new:
            return (
                f"the id derived from its {derived.source.label} is {derived.new.display}, "
                f"not {new.display}"
            )
        check_renumber(
            nodes,
            keys,
            old=old,
            new=new,
            pending_public=pending_public,
            new_has_pending=pending_keys.load_pending(db_path, new, log_level=logging.DEBUG)
            is not None,
        )
    except DbError as exc:
        return exc.message
    return None


def _guarded(
    moves: tuple[KeyMove, ...], db: OdsDatabase, settings: Settings
) -> tuple[KeyMove, ...]:
    """Drop the moves already undone, and mark each one ``mesh db renumber OLD`` would refuse.

    See :func:`_left_behind` and :func:`renumber_refusal`.
    A move whose check fails unexpectedly is kept unmarked (the command
    applies the guards itself): one node's failure never costs the others'
    hints, nor ``mesh health`` its whole key summary.
    """
    if not moves:
        return moves
    nodes, keys = NodeRepository(db), KeyRepository(db)
    return tuple(
        _marked(move, nodes, keys, settings.db_path)
        for move in moves
        if not _left_behind(move, nodes)
    )


def _left_behind(move: KeyMove, nodes: NodeRepository) -> bool:
    """Tell whether ``move`` would only take a row back to an id it was moved away from.

    The row's notes say it had the id until a day (see
    :func:`~meshprovision.db.renumber.renumber_note`), and the id was not
    heard with the key after that day.
    """
    record = nodes.find(NodeId.from_hex(move.old))
    left = None if record is None else former_ids(record.notes).get(move.new)
    return left is not None and heard_by(move.last_heard, left)


def _marked(move: KeyMove, nodes: NodeRepository, keys: KeyRepository, db_path: Path) -> KeyMove:
    """Mark one move with why ``mesh db renumber OLD`` would refuse it, if it would."""
    try:
        refused = renumber_refusal(nodes, keys, db_path, move)
    except Exception as exc:  # one node's check must not cost the rest
        _logger.debug("renumber guards not checked for %s: %s", move.old, exc, exc_info=True)
        return move
    return dataclasses.replace(move, refused=refused)


def _check_cache(settings: Settings, *, create: bool) -> None:
    """Raise :class:`SettingsError` unless the cache directory is set and trusted.

    ``create`` ``False`` leaves a missing directory missing (nothing to read).
    """
    check_cache_root(settings.require_cache_dir(), create=create)


def _scanned(
    settings: Settings,
    *,
    active: Iterable[NodeId] | None,
    fetch: bool,
    client: Callable[[], AbstractContextManager[CachedHTTPClient]] | None,
    now: float,
) -> tuple[KeyData, tuple[FleetNode, ...], dict[str, KeyScan], OdsDatabase]:
    """Load the database and the key data (refreshing as allowed); scan each stored region.

    ``active`` ``None`` takes our active nodes from the database. The
    database is returned as loaded, strictly read-only.
    """
    cache_dir = settings.require_cache_dir()
    db = OdsDatabase(settings.db_path)
    db.load()
    fleet = fleet_of(db)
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
    return data, fleet, scans, db

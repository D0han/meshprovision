"""Stored ``mesh network`` key data for the renumber-hint tests: a node heard before and after.

The renumber hints read what ``mesh network`` stored and never fetch, so the
tests write the stores directly: a region fetched a while ago, and the key
sightings of a node of ours under its old id and then under the id firmware
2.8 derives from its key. Digests only, as the store keeps them.
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Final

import httpx
import respx

from meshprovision.crypto.redact import fingerprint
from meshprovision.health.history import DAY_SECONDS, HOUR_SECONDS, floor_hour
from meshprovision.network.keys import KEY_DIGEST_CHARS, KeySeen
from meshprovision.network.keystore import KeyStore
from meshprovision.network.store import NETWORK_DIRNAME, RegionStore

if TYPE_CHECKING:
    from collections.abc import Iterator

    from meshprovision.nodeid import NodeId

__all__ = ["HEARD_BEFORE", "no_requests", "seed_move", "seed_region"]

HEARD_BEFORE: Final[float] = 2 * DAY_SECONDS
"""How long before now the old id was first heard."""


def _directory(env: dict[str, str]) -> Path:
    return Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME


def seed_region(env: dict[str, str], region: str = "PL", *, fetched_ago: float = 600.0) -> None:
    """Record ``region`` as fetched ``fetched_ago`` seconds ago, with no traffic."""
    RegionStore(_directory(env)).update(region, [], fetched_at=time.time() - fetched_ago)


def _seen(node: NodeId, digest: str, first: float, last: float, *, derived: bool) -> KeySeen:
    hours = tuple(range(floor_hour(first), floor_hour(last) + 1, HOUR_SECONDS))
    return KeySeen(node.hex, digest, first, last, hours, short_name="D0h4", derived=derived)


def seed_move(
    env: dict[str, str],
    *,
    old: NodeId,
    new: NodeId,
    public_key: bytes,
    region: str = "PL",
    old_heard: bool = True,
    fetched_ago: float = 600.0,
    quiet: float = 18 * HOUR_SECONDS,
) -> float:
    """Store ``old`` heard with ``public_key`` (unless not ``old_heard``), then ``new``.

    ``old`` is last heard ``quiet`` seconds before ``new`` is first heard.

    Returns:
        When ``new`` was last heard, epoch seconds.
    """
    now = time.time()
    digest = fingerprint(public_key, chars=KEY_DIGEST_CHARS)
    seed_region(env, region, fetched_ago=fetched_ago)
    first = now - HEARD_BEFORE + DAY_SECONDS
    seen = [_seen(new, digest, first, now - fetched_ago - 60, derived=True)]
    if old_heard:
        seen.append(
            _seen(old, digest, first - quiet - 6 * HOUR_SECONDS, first - quiet, derived=False)
        )
    KeyStore(_directory(env)).update(region, seen)
    return seen[0].last


@contextmanager
def no_requests() -> Iterator[respx.Route]:
    """Answer every HTTP request with a 500; the caller asserts the route was never called."""
    with respx.mock(assert_all_called=False) as router:
        yield router.route().mock(return_value=httpx.Response(500))

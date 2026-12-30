"""When a node was last asked for its node info over the radio, and whether it answered.

``<cache dir>/learn/asked.json`` holds one entry for each gateway and node::

    {
        "v": 1,
        "node_info": [
            {
                "gateway": "deadbe0a",
                "node_id": "deadbe01",
                "at": "2026-12-30T09:12:00+00:00",
                "is_received": true,
                "is_answered": true,
                "recorded_in": "/home/me/nodes.ods",
            }
        ],
    }

Firmware from 2.7 on sends its node info to the same asker once in 12 hours. Up to 2.8.3 every
request the node gets begins that time again, a vain one too; from 2.8.4 only an answer does
(``NodeInfoModule.cpp``). So a request the node got and did not answer may have begun it. One that
nothing shows it got says nothing. A vain request after an answer is not counted: at worst a node
is asked in vain once more. Holds no key and nothing the node said. A file that cannot be
read counts as empty: at worst a node is asked once too often.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from meshprovision.datasources.json_store import make_private_dirs, read_json, write_json
from meshprovision.db.locking import exclusive_lock
from meshprovision.errors import MeshprovisionError, NodeIdError
from meshprovision.nodeid import NodeId

if TYPE_CHECKING:
    from pathlib import Path

__all__ = [
    "ASKED_FILENAME",
    "SILENCE",
    "Asked",
    "last_asked",
    "note_asked",
    "read_asked",
    "silent_until",
]

ASKED_FILENAME: Final[str] = "learn/asked.json"
"""The file, in the cache directory."""

SILENCE: Final[timedelta] = timedelta(hours=12)
"""How long a node does not send its node info to the same asker again."""

_MAX_ENTRIES: Final[int] = 2000
_MAX_BYTES: Final[int] = 1024 * 1024
_VERSION: Final[int] = 1
_WHAT: Final[str] = "times of the last node info requests"
_LOCK_SECONDS: Final[float] = 2.0

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Asked:
    """The last request for node info from one gateway to one node.

    Attributes:
        gateway: The gateway's hex digits.
        node: The node's hex digits.
        at: When it was asked, or answered, in UTC.
        is_received: Whether the node showed that it got the request.
        is_answered: Whether its answer came.
        recorded_in: The database its answer was compared with and written to, by
            :func:`meshprovision.learn.journal.database_name`; ``""`` for none.
    """

    gateway: str
    node: str
    at: datetime
    is_received: bool
    is_answered: bool
    recorded_in: str = ""

    @property
    def topic(self) -> tuple[str, str]:
        """The gateway and the node."""
        return self.gateway, self.node


def silent_until(asked: Asked | None, now: datetime) -> datetime | None:
    """Return until when a node will probably not send its node info to this gateway.

    Args:
        asked: The last request, ``None`` when there was none.
        now: The time, in UTC.

    Returns:
        The time, or ``None`` when nothing speaks against asking. So it is for a request dated
        in the future, from before this computer's clock was set back.
    """
    if asked is None or not asked.is_received or asked.at > now:
        return None
    until = asked.at + SILENCE
    return until if now < until else None


def last_asked(entries: Iterable[Asked], gateway: str, node: str) -> Asked | None:
    """Return the last request from a gateway to a node, ``None`` when there was none.

    Args:
        entries: What :func:`read_asked` returned.
        gateway: The gateway's hex digits.
        node: The node's hex digits.
    """
    return next((entry for entry in entries if entry.topic == (gateway, node)), None)


def note_asked(cache_dir: Path, asked: Asked) -> bool:
    """Keep a request in place of the one before. Never raises.

    One without an answer does not replace an answer after which the node is still silent: the
    time runs from the answer. Neither does one that nothing shows the node got replace one
    that it got.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        asked: The request.

    Returns:
        Whether the file has it.
    """
    path = cache_dir / ASKED_FILENAME
    try:
        make_private_dirs(path.parent)
        with exclusive_lock(path, timeout=_LOCK_SECONDS):
            entries = read_asked(cache_dir)
            before = last_asked(entries, *asked.topic)
            if before is not None and silent_until(before, asked.at) is not None:
                is_less = before.is_answered or not asked.is_received
                if is_less and not asked.is_answered:
                    return True
            others = [entry for entry in entries if entry.topic != asked.topic]
            kept = [*others, asked][-_MAX_ENTRIES:]
            document = {"v": _VERSION, "node_info": [_to_json(entry) for entry in kept]}
            return write_json(path, document, what=_WHAT)
    except (OSError, MeshprovisionError) as exc:
        _logger.debug("could not write the %s: %s", _WHAT, exc)
        return False


def read_asked(cache_dir: Path) -> tuple[Asked, ...]:
    """Read the requests, the one noted last at the end. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
    """
    document = read_json(cache_dir / ASKED_FILENAME, max_bytes=_MAX_BYTES, what=_WHAT)
    if not isinstance(document, dict) or document.get("v") != _VERSION:
        return ()
    entries = document.get("node_info")
    found = (_from_json(entry) for entry in (entries if isinstance(entries, list) else ()))
    return tuple(entry for entry in found if entry is not None)


def _to_json(asked: Asked) -> dict[str, object]:
    document = dataclasses.asdict(asked)
    node = document.pop("node")
    return {**document, "node_id": node, "at": asked.at.astimezone(UTC).isoformat()}


def _from_json(entry: object) -> Asked | None:
    """Read one entry, ``None`` when it has another shape."""
    if not isinstance(entry, dict):
        return None
    flags = (entry.get("is_received"), entry.get("is_answered"))
    recorded_in = entry.get("recorded_in", "")
    try:
        gateway, node = (NodeId.from_hex(entry[key]).hex for key in ("gateway", "node_id"))
        at = datetime.fromisoformat(entry["at"])
        if at.tzinfo is None:
            return None
        at = at.astimezone(UTC)  # some dates of year 1 and 9999 have none in UTC
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError, NodeIdError):
        return None
    if not isinstance(recorded_in, str):
        return None
    if not all(isinstance(flag, bool) for flag in flags):
        return None
    return Asked(gateway, node, at, bool(flags[0]), bool(flags[1]), recorded_in)

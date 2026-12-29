"""The airtime journal: what the commands of the last hour cost one relay.

``<cache dir>/dm/airtime.json`` holds one charge per command sent, whatever the gateway and
the node, because they share the relays::

    {
        "version": 1,
        "charges": [{"time": 1798460639.1, "node_id": "deadbe01", "relay_seconds": 2.552}],
    }

``mesh dm ask --transmit`` writes the charge before it sends, and never takes one back. A
journal that is there but cannot be read is not an empty one: :func:`read_journal` returns
``None``, and the plan refuses.
The rules on it are pure, in :mod:`meshprovision.remote.dm_plan`.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from meshprovision.datasources.json_store import read_json, write_json
from meshprovision.errors import NodeIdError
from meshprovision.nodeid import NodeId
from meshprovision.remote.dm_plan import AirtimeCharge

__all__ = ["JOURNAL_FILENAME", "read_journal", "write_journal"]

JOURNAL_FILENAME: Final[str] = "dm/airtime.json"
"""The journal, in the cache directory."""

JOURNAL_VERSION: Final[int] = 1
"""On-disk schema version. A journal of any other version is not read."""

_WHAT: Final[str] = "airtime journal"

_MAX_BYTES: Final[int] = 256 * 1024
"""The largest file read; an hour of commands takes a few kilobytes."""


def read_journal(cache_dir: Path) -> tuple[AirtimeCharge, ...] | None:
    """Read the journal. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.

    Returns:
        The charges in file order, none when there is no journal, or ``None`` when there is
        one that cannot be read or has another shape.
    """
    path = cache_dir / JOURNAL_FILENAME
    try:
        path.lstat()
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    document = read_json(path, max_bytes=_MAX_BYTES, what=_WHAT)
    if not isinstance(document, dict) or document.get("version") != JOURNAL_VERSION:
        return None
    entries = document.get("charges")
    if not isinstance(entries, list):
        return None
    charges = [_charge(entry) for entry in entries]
    known = tuple(charge for charge in charges if charge is not None)
    return known if len(known) == len(charges) else None


def write_journal(cache_dir: Path, charges: Sequence[AirtimeCharge]) -> bool:
    """Replace the journal, atomically and owner-only. The caller holds its lock.

    It is flushed to the disk first: a power cut just after the command went out must not
    take back its charge.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        charges: Every charge to keep.

    Returns:
        Whether it was written; when not, nothing may be sent.
    """
    document = {
        "version": JOURNAL_VERSION,
        "charges": [
            {
                "time": charge.time,
                "node_id": charge.node.removeprefix("!"),
                "relay_seconds": charge.relay_seconds,
            }
            for charge in charges
        ],
    }
    return write_json(cache_dir / JOURNAL_FILENAME, document, what=_WHAT, durable=True)


def _charge(entry: object) -> AirtimeCharge | None:
    """Build one charge, ``None`` when the entry has another shape."""
    if not isinstance(entry, dict):
        return None
    time, seconds = _number(entry.get("time")), _number(entry.get("relay_seconds"))
    node_id = entry.get("node_id")
    if time is None or seconds is None or not isinstance(node_id, str):
        return None
    try:
        node = NodeId.from_hex(node_id)
    except NodeIdError:
        return None
    return AirtimeCharge(time=time, node=node.display, relay_seconds=seconds)


def _number(value: object) -> float | None:
    """Return a finite number of 0 or more, ``None`` for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) and number >= 0 else None

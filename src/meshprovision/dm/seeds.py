"""The notes of image transfers: which node was asked with ``!seed`` to send to which.

``<cache dir>/dm/seeds.json`` holds one note per sending node::

    {
        "version": 1,
        "seeds": [
            {
                "node_id": "deadbe01",
                "target_id": "deadbe02",
                "asked_at": 1798460639.1,
                "confirmed": true,
            }
        ],
    }

``mesh dm seed`` writes the note before it sends, under the lock of the airtime journal, and
``mesh dm seed-stop`` removes it once the node answers ``OK``. A transfer also counts as over
when a later stored answer to ``!ota`` says that the target's copy is verified
(:func:`finishing_reply`). mesh sees nothing of a transfer itself: a note says what was asked,
not what the node does.

A file that is there but cannot be read is not an empty one: :func:`read_seeds` returns
``None``, and the plan refuses.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from meshprovision.datasources.json_store import read_json, write_json
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore, StoredReply
from meshprovision.errors import NodeIdError
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import SeedNote

__all__ = [
    "SEEDS_FILENAME",
    "active_seeds",
    "finishing_reply",
    "last_ota_reply",
    "read_seeds",
    "write_seeds",
]

SEEDS_FILENAME: Final[str] = "dm/seeds.json"
"""The notes, in the cache directory."""

SEEDS_VERSION: Final[int] = 1
"""On-disk schema version. A file of any other version is not read."""

_WHAT: Final[str] = "transfer notes"
_MAX_BYTES: Final[int] = 256 * 1024
_VERIFIED: Final[str] = "verified"
_OTA_PARSER_PREFIX: Final[str] = f"{DmCommand.OTA}/"


def read_seeds(cache_dir: Path) -> tuple[SeedNote, ...] | None:
    """Read the notes. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.

    Returns:
        The notes in file order, none when there is no file, or ``None`` when there is one
        that cannot be read or has another shape.
    """
    path = cache_dir / SEEDS_FILENAME
    try:
        path.lstat()
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    document = read_json(path, max_bytes=_MAX_BYTES, what=_WHAT)
    if not isinstance(document, dict) or document.get("version") != SEEDS_VERSION:
        return None
    entries = document.get("seeds")
    if not isinstance(entries, list):
        return None
    notes = [_note(entry) for entry in entries]
    known = tuple(note for note in notes if note is not None)
    return known if len(known) == len(notes) else None


def write_seeds(cache_dir: Path, notes: Sequence[SeedNote]) -> bool:
    """Replace the notes, atomically, owner-only and flushed. The caller holds the lock.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        notes: Every note to keep.

    Returns:
        Whether they were written.
    """
    document = {
        "version": SEEDS_VERSION,
        "seeds": [
            {
                "node_id": note.node.removeprefix("!"),
                "target_id": note.target.removeprefix("!"),
                "asked_at": note.asked_at,
                "confirmed": note.confirmed,
            }
            for note in notes
        ],
    }
    return write_json(cache_dir / SEEDS_FILENAME, document, what=_WHAT, durable=True)


def active_seeds(cache_dir: Path) -> tuple[SeedNote, ...] | None:
    """Read the notes of the transfers that are not known to be over.

    Args:
        cache_dir: The cache directory, once it passed the trust check.

    Returns:
        The notes, or ``None`` when they cannot be read.
    """
    notes = read_seeds(cache_dir)
    if notes is None:
        return None
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    return tuple(note for note in notes if finishing_reply(note, store) is None)


def finishing_reply(note: SeedNote, store: ReplyStore) -> StoredReply | None:
    """Find the stored answer to ``!ota`` that says a transfer is over.

    Args:
        note: The transfer.
        store: The stored replies.

    Returns:
        The first one stored after the node was asked in which it calls the target's copy
        verified, or ``None``. One without a line about a transfer proves nothing.
    """
    for reply in store.of_node(NodeId.from_hex(note.node.removeprefix("!"))).replies:
        fields = parse_reply(reply.command, reply.parts).fields
        if (
            reply.stored_at.timestamp() > note.asked_at
            and fields.get("seed_state") == _VERIFIED
            and fields.get("seed_target") == note.target.removeprefix("!")
        ):
            return reply
    return None


def last_ota_reply(store: ReplyStore, node: NodeId) -> StoredReply | None:
    """Return the newest stored answer of a node to ``!ota``, ``None`` without one.

    Args:
        store: The stored replies.
        node: The node.

    Returns:
        Also one mesh received without having asked, when it can tell that it is one.
    """
    for reply in reversed(store.of_node(node).replies):
        if reply.command is DmCommand.OTA:
            return reply
        parser = parse_reply(reply.command, reply.parts).parser
        if parser is not None and parser.startswith(_OTA_PARSER_PREFIX):
            return reply
    return None


def _note(entry: object) -> SeedNote | None:
    """Build one note, ``None`` when the entry has another shape."""
    if not isinstance(entry, dict):
        return None
    node, target = _label(entry.get("node_id")), _label(entry.get("target_id"))
    asked_at, confirmed = _time(entry.get("asked_at")), entry.get("confirmed")
    if node is None or target is None or asked_at is None or not isinstance(confirmed, bool):
        return None
    return SeedNote(node, target, asked_at, confirmed)


def _label(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return NodeId.from_hex(value).display
    except NodeIdError:
        return None


def _time(value: object) -> float | None:
    """Return a time that has a date, ``None`` for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        time = float(value)
        datetime.fromtimestamp(time, tz=UTC)
    except (OverflowError, ValueError, OSError):
        return None
    return time if math.isfinite(time) and time >= 0 else None

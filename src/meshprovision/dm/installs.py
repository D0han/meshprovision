"""The notes of ``!install``, and what a node last said of the image it holds.

``<cache dir>/dm/installs.json`` holds when each node was last asked to install::

    {"version": 1, "installs": [{"node_id": "deadbe01", "asked_at": 1798460639.1}]}

``mesh dm install`` writes the note before it sends, under the lock of the airtime journal, so
that a second run does not send another one while the node reboots. A note says what was asked,
not what the node did. One that no longer matters is dropped with the next write.

A file that is there but cannot be read is not an empty one: :func:`read_installs` returns
``None``, and the plan refuses.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Final

from meshprovision.datasources.json_store import read_json, write_json
from meshprovision.dm.parse import parse_reply
from meshprovision.dm.seeds import _label, _time, last_ota_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.nodeid import NodeId
from meshprovision.remote.dm_install import INSTALL_GAP_SECONDS
from meshprovision.remote.plan_types import InstallFacts, InstallNote, OtaReply

__all__ = [
    "INSTALLS_FILENAME",
    "install_facts",
    "read_installs",
    "with_install",
    "write_installs",
]

INSTALLS_FILENAME: Final[str] = "dm/installs.json"
"""The notes, in the cache directory."""

INSTALLS_VERSION: Final[int] = 1
"""On-disk schema version. A file of any other version is not read."""

_WHAT: Final[str] = "install notes"
_MAX_BYTES: Final[int] = 256 * 1024


def read_installs(cache_dir: Path) -> tuple[InstallNote, ...] | None:
    """Read the notes. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.

    Returns:
        The notes in file order, none when there is no file, or ``None`` when there is one
        that cannot be read or has another shape.
    """
    path = cache_dir / INSTALLS_FILENAME
    try:
        path.lstat()
    except FileNotFoundError:
        return ()
    except OSError:
        return None
    document = read_json(path, max_bytes=_MAX_BYTES, what=_WHAT)
    if not isinstance(document, dict) or document.get("version") != INSTALLS_VERSION:
        return None
    entries = document.get("installs")
    if not isinstance(entries, list):
        return None
    notes = [_note(entry) for entry in entries]
    known = tuple(note for note in notes if note is not None)
    return known if len(known) == len(notes) else None


def write_installs(cache_dir: Path, notes: Sequence[InstallNote]) -> bool:
    """Replace the notes, atomically, owner-only and flushed. The caller holds the lock.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        notes: Every note to keep.

    Returns:
        Whether they were written.
    """
    document = {
        "version": INSTALLS_VERSION,
        "installs": [
            {"node_id": note.node.removeprefix("!"), "asked_at": note.asked_at} for note in notes
        ],
    }
    return write_json(cache_dir / INSTALLS_FILENAME, document, what=_WHAT, durable=True)


def with_install(notes: Sequence[InstallNote], new: InstallNote) -> tuple[InstallNote, ...]:
    """Return the notes with a new one, without the node's earlier one and those too old to count.

    Args:
        notes: The notes so far.
        new: The new one.
    """
    kept = (
        note
        for note in notes
        if note.node != new.node and new.asked_at - note.asked_at < INSTALL_GAP_SECONDS
    )
    return (*kept, new)


def install_facts(cache_dir: Path, node: NodeId) -> InstallFacts:
    """Read what the plan of ``!install`` goes by. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        node: The node to install on.

    Returns:
        Its newest stored answer to ``!ota``, also one of a form mesh cannot read, and the
        notes.
    """
    stored = last_ota_reply(ReplyStore(cache_dir / REPLIES_DIRNAME), node)
    notes = read_installs(cache_dir)
    if stored is None:
        return InstallFacts(None, notes)
    fields = parse_reply(stored.command, stored.parts).fields
    reply = OtaReply(
        id=stored.id,
        stored_at=stored.stored_at.timestamp(),
        parts=stored.parts,
        state=str(fields.get("ota_state", "")),
        version=str(fields.get("ota_version", "")),
        done=int(str(fields.get("ota_done", 0))),
        total=int(str(fields.get("ota_total", 0))),
    )
    return InstallFacts(reply, notes)


def _note(entry: object) -> InstallNote | None:
    """Build one note, ``None`` when the entry has another shape."""
    if not isinstance(entry, dict):
        return None
    node, asked_at = _label(entry.get("node_id")), _time(entry.get("asked_at"))
    return None if node is None or asked_at is None else InstallNote(node, asked_at)

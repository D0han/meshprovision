"""The notes of ``!install``, and what a node last said of the image it holds.

``<cache dir>/dm/installs.json`` holds when each node was last asked to install::

    {"version": 1, "installs": [{"node_id": "deadbe01", "asked_at": 1798460639.1}]}

``mesh dm install`` writes the note before it sends, under the lock of the airtime journal, so
that a second run does not send another one while the node reboots, and so that an answer to
``!ota`` from before it no longer counts. A note says what was asked, not what the node did. One
older than any answer that could count is dropped with the next write.

A file that is there but cannot be read is not an empty one: :func:`read_installs` returns
``None``, and the plan refuses.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Final

from meshprovision.datasources.json_store import read_json, write_json
from meshprovision.dm.known_versions import is_left_over
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.seed_lines import ActAnswer
from meshprovision.dm.seeds import _label, _time, last_ota_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore, StoredReply
from meshprovision.nodeid import NodeId
from meshprovision.remote.dm_install import OTA_REPLY_SECONDS
from meshprovision.remote.plan_types import InstallFacts, InstallNote, OtaReply

__all__ = [
    "INSTALLS_FILENAME",
    "install_facts",
    "is_installed",
    "read_installs",
    "with_install",
    "write_installs",
]

INSTALLS_FILENAME: Final[str] = "dm/installs.json"
"""The notes, in the cache directory."""

INSTALLS_VERSION: Final[int] = 1
"""On-disk schema version. A file of any other version is not read."""

_WHAT: Final[str] = "install notes"
_INSTALL_PARSER_PREFIX: Final[str] = f"{DmCommand.INSTALL}/"
_NO_IMAGE_WAITS: Final[frozenset[str]] = frozenset(
    {ActAnswer.NOT_READY, ActAnswer.ALREADY_INSTALLED}
)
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
        if note.node != new.node and new.asked_at - note.asked_at <= OTA_REPLY_SECONDS
    )
    return (*kept, new)


def install_facts(cache_dir: Path, node: NodeId) -> InstallFacts:
    """Read what the plan of ``!install`` goes by. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        node: The node to install on.

    Returns:
        Its newest stored answer to ``!ota``, also one of a form mesh cannot read, the notes,
        and what later answers to ``!ver`` and ``!install`` say of the image.
    """
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    stored = last_ota_reply(store, node)
    notes = read_installs(cache_dir)
    if stored is None:
        return InstallFacts(None, notes)
    return InstallFacts(
        _image(stored),
        notes,
        later=_later_ver(store, stored),
        declined=_later_refusal(store, stored),
    )


def is_installed(cache_dir: Path, node: NodeId, version: str, *, since: float) -> bool:
    """Tell whether a node was seen to run an image, or was asked to install one.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        node: The node that received the image.
        version: The version of the image.
        since: When the image was complete, in Unix seconds; only an install noted later
            counts.

    Returns:
        ``True`` when the newest stored answer that names what the node runs or holds says
        that it runs ``version``, or when mesh noted an install. Nothing is written.
    """
    label = node.display
    if any(n.node == label and n.asked_at > since for n in read_installs(cache_dir) or ()):
        return True
    replies = ReplyStore(cache_dir / REPLIES_DIRNAME).of_node(node).replies
    for reply in reversed(replies):
        fields = parse_reply(reply.command, reply.parts).fields
        runs = fields.get("firmware_version")
        if runs is None and fields.get("ota_state") == "installed":
            runs = "" if is_left_over(reply, replies) else fields.get("ota_version")
        if runs is not None or "ota_state" in fields:
            return bool(version) and runs == version
    return False


def _later_ver(store: ReplyStore, ota: StoredReply) -> OtaReply | None:
    """Return the newest answer to ``!ver`` after ``ota`` that names an image, if any."""
    for reply in reversed(store.of_node(ota.node).replies):
        if reply.id == ota.id:
            return None
        # Only an answer to !ver: any to !ota after this one would be the newest itself.
        if "ota_state" in parse_reply(reply.command, reply.parts).fields:
            return _image(reply)
    return None


def _later_refusal(store: ReplyStore, ota: StoredReply) -> str:
    """Return the last answer after ``ota`` by which the node has no image to install."""
    for reply in reversed(store.of_node(ota.node).replies):
        if reply.id == ota.id:
            break
        parsed = parse_reply(reply.command, reply.parts)
        answer = str(parsed.fields.get("answer", ""))
        is_install = (parsed.parser or "").startswith(_INSTALL_PARSER_PREFIX)
        if is_install and answer in _NO_IMAGE_WAITS:
            return answer
    return ""


def _image(stored: StoredReply) -> OtaReply:
    """Read what an answer says of the image the node holds."""
    fields = parse_reply(stored.command, stored.parts).fields
    return OtaReply(
        id=stored.id,
        stored_at=stored.stored_at.timestamp(),
        parts=stored.parts,
        state=str(fields.get("ota_state", "")),
        version=str(fields.get("ota_version", "")),
        done=int(str(fields.get("ota_done", 0))),
        total=int(str(fields.get("ota_total", 0))),
    )


def _note(entry: object) -> InstallNote | None:
    """Build one note, ``None`` when the entry has another shape."""
    if not isinstance(entry, dict):
        return None
    node, asked_at = _label(entry.get("node_id")), _time(entry.get("asked_at"))
    return None if node is None or asked_at is None else InstallNote(node, asked_at)

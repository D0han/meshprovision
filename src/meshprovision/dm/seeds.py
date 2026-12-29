"""The notes of image transfers: which node was asked with ``!seed`` to send to which.

``<cache dir>/dm/seeds.json`` holds one note per sending node::

    {
        "version": 1,
        "seeds": [
            {
                "node_id": "deadbe01",
                "target_id": "deadbe02",
                "asked_at": 1798460639.1,
                "version": "2.8.4.2612262108",
                "confirmed": true,
                "finished_at": null,
                "state": "",
            }
        ],
    }

``mesh dm seed`` writes the note before it sends, under the lock of the airtime journal, and
``mesh dm seed-stop`` removes it once the node answers ``OK seed stopped`` or
``NO seed running``. A transfer also counts as over when a later stored answer to ``!ota``
names a state in which it ended, or the node wrote its result by itself (:func:`end_state`).
The ``state`` of a note that is not over is ``busy`` when the node answered so: it does not
send this image, but may send or receive another, until an answer to ``!ota`` shows none.
That is written to the note too, as the store keeps only the newest replies. mesh sees
nothing of a transfer itself: a note says what was asked, not what the node does.

A file that is there but cannot be read is not an empty one: :func:`read_seeds` returns
``None``, and the plan refuses.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from meshprovision.datasources.json_store import read_json, write_json
from meshprovision.dm.answers import STARTED, act_answer
from meshprovision.dm.parse import SEED_RESULT_PARSER, DmCommand, ParsedReply, parse_reply
from meshprovision.dm.seed_lines import ENDED_STATES, SeedState, seed_results
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore, StoredReply
from meshprovision.errors import NodeIdError
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import SeedNote

__all__ = [
    "SEEDS_FILENAME",
    "active_seeds",
    "end_state",
    "finished_by",
    "last_ota_reply",
    "read_seeds",
    "with_finishes",
    "write_seeds",
]

SEEDS_FILENAME: Final[str] = "dm/seeds.json"
"""The notes, in the cache directory."""

SEEDS_VERSION: Final[int] = 1
"""On-disk schema version. A file of any other version is not read."""

_WHAT: Final[str] = "transfer notes"
_MAX_BYTES: Final[int] = 256 * 1024
_RESULT_ENDS: Final[frozenset[SeedState]] = ENDED_STATES | {SeedState.SENT}
"""A node writes a result only when it is done, also when the receiver did not confirm."""

_IN_USE: Final[frozenset[str]] = frozenset({"receiving", "verifying", "installing"})
"""What a node says it does with an image while it cannot send one."""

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
                "version": note.version,
                "confirmed": note.confirmed,
                "finished_at": note.finished_at,
                "state": note.state,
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
    return tuple(note for note in with_finishes(cache_dir, notes) if note.finished_at is None)


def with_finishes(cache_dir: Path, notes: Sequence[SeedNote]) -> tuple[SeedNote, ...]:
    """Fill in when a transfer ended, where a stored answer says so and its note does not yet.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        notes: The notes.

    Returns:
        The notes, in the same order. Nothing is written.
    """
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    return tuple(_with_finish(note, store) for note in notes)


def _with_finish(note: SeedNote, store: ReplyStore) -> SeedNote:
    if note.finished_at is not None:
        return note
    for reply in store.of_node(NodeId.from_hex(note.node.removeprefix("!"))).replies:
        if (state := end_state(note, reply)) is not None:
            return finished_by(note, reply, state)
    return note


def finished_by(note: SeedNote, reply: StoredReply, state: SeedState) -> SeedNote:
    """Return the note of a transfer that is over, by the reply that says so.

    Args:
        note: The note.
        reply: The reply.
        state: The :func:`end_state` it names.
    """
    return dataclasses.replace(note, finished_at=reply.stored_at.timestamp(), state=state.value)


def end_state(note: SeedNote, reply: StoredReply) -> SeedState | None:
    """Tell in which state a transfer ended, if a stored reply says that it did.

    Args:
        note: The transfer.
        reply: A stored reply of any node.

    Returns:
        The state in a reply of the sending node, stored after it was asked: in the result it
        wrote by itself for that target, or in an answer to ``!ota`` that also names the
        version noted. One that names another version may show the line of an earlier transfer.
        ``busy`` for the note of a node that was busy, once an answer to ``!ota`` shows no
        transfer any more. ``None`` for any other reply, and while the transfer goes on.
    """
    if reply.node.display != note.node or reply.stored_at.timestamp() <= note.asked_at:
        return None
    for result in reversed(seed_results(_since_start(reply))):
        if result.target == note.target and result.state in _RESULT_ENDS:
            return result.state
    parsed = parse_reply(reply.command, reply.parts)
    fields = parsed.fields
    if note.state == SeedState.BUSY:
        return SeedState.BUSY if _is_free(parsed) else None
    state = fields.get("seed_state")
    if (
        state not in ENDED_STATES
        or fields.get("seed_target") != note.target.removeprefix("!")
        or fields.get("ota_version") != note.version
    ):
        return None
    return SeedState(str(state))


def _since_start(reply: StoredReply) -> Sequence[str]:
    """Leave out what came before the answer that a transfer runs: it is of an earlier one."""
    if reply.command is DmCommand.SEED:
        for index, part in enumerate(reply.parts):
            if act_answer(DmCommand.SEED, [part]) in STARTED:
                return reply.parts[index:]
    return reply.parts


def _is_free(parsed: ParsedReply) -> bool:
    """Whether an answer to ``!ota``, read to its last line, shows no transfer that runs."""
    if not (parsed.parser or "").startswith(_OTA_PARSER_PREFIX) or parsed.unparsed:
        return False
    state = parsed.fields.get("seed_state", SeedState.IDLE)
    is_sending = state != SeedState.IDLE and state not in ENDED_STATES
    return not is_sending and parsed.fields.get("node_phase") not in _IN_USE


def last_ota_reply(store: ReplyStore, node: NodeId) -> StoredReply | None:
    """Return the newest stored answer of a node to ``!ota``, ``None`` without one.

    Args:
        store: The stored replies.
        node: The node.

    Returns:
        Also one mesh received without having asked, when it can tell that it is one.
    """
    for reply in reversed(store.of_node(node).replies):
        parser = parse_reply(reply.command, reply.parts).parser
        if parser == SEED_RESULT_PARSER:
            continue  # about a transfer that ended, not about the image it holds
        if reply.command is DmCommand.OTA:
            return reply
        if parser is not None and parser.startswith(_OTA_PARSER_PREFIX):
            return reply
    return None


def _note(entry: object) -> SeedNote | None:
    """Build one note, ``None`` when the entry has another shape."""
    if not isinstance(entry, dict):
        return None
    node, target = _label(entry.get("node_id")), _label(entry.get("target_id"))
    asked_at, confirmed = _time(entry.get("asked_at")), entry.get("confirmed")
    version = entry.get("version")
    if node is None or target is None or asked_at is None:
        return None
    if not isinstance(version, str) or not isinstance(confirmed, bool):
        return None
    if "finished_at" not in entry:
        return None
    finished_at, state = _time(entry["finished_at"]), entry.get("state", "")
    if not isinstance(state, str):
        return None
    if finished_at is None and entry["finished_at"] is not None:
        return None
    return SeedNote(node, target, asked_at, version, confirmed, finished_at, state)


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

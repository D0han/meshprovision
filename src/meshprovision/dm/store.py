"""``ReplyStore``: the replies of nodes, each as one JSON file in the cache directory.

A reply is ``<cache dir>/dm/replies/<id>.json``, its id being the node's and
the time it was stored (``deadbe01-20261228T200000Z``). It is created
owner-only in an owner-only directory and never changed, so two ``mesh``
processes cannot lose one another's. It holds the raw text; what
:mod:`meshprovision.dm.parse` makes of it is worked out again on every
read, so a newer mesh may read more out of an old reply. Only the id of the
parser that knew it when it was stored is kept beside it.

**Bounds.** A reply holds at most :data:`MAX_REPLY_SIZE` characters. After
each write the oldest replies beyond :data:`MAX_REPLIES_PER_NODE` of that
node, and beyond :data:`MAX_REPLIES` in all, are deleted.

A file that is damaged or of another version is never an error: it is
counted, not shown (:attr:`NodeReplies.unusable`).
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from meshprovision.datasources.json_store import create_json, read_json, sweep_temps
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.errors import CacheError, DmReplyError
from meshprovision.nodeid import NodeId

__all__ = [
    "MAX_REPLIES",
    "MAX_REPLIES_PER_NODE",
    "MAX_REPLY_SIZE",
    "REPLIES_DIRNAME",
    "NodeReplies",
    "ReplyStore",
    "StoredReply",
    "until",
]

REPLIES_DIRNAME: Final[str] = "dm/replies"
"""The store's directory, in the cache directory."""

REPLY_VERSION: Final[int] = 1
"""On-disk schema version. A file with any other version is not used."""

MAX_REPLY_SIZE: Final[int] = 16 * 1024
"""The most characters one reply holds, in all its parts; a message is at most about 230."""

MAX_REPLIES_PER_NODE: Final[int] = 50
"""The most replies kept of one node."""

MAX_REPLIES: Final[int] = 1000
"""The most replies kept in all."""

_MAX_FILE_BYTES: Final[int] = 16 * MAX_REPLY_SIZE
"""The largest file read: JSON writes a character in at most 12 bytes."""

CLOCK_SLACK_SECONDS: Final[int] = 5 * 60
"""How far a stored time may lie ahead before the clock must have been wrong once."""

_MAX_SAME_SECOND: Final[int] = 999
_STAMP_FORMAT: Final[str] = "%Y%m%dT%H%M%SZ"
_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"([0-9a-f]{8})-([0-9]{8}T[0-9]{6}Z)(?:-([1-9][0-9]{0,2}))?"
)
_WHAT: Final[str] = "stored reply"


@dataclass(frozen=True, slots=True)
class StoredReply:
    """One stored reply.

    Attributes:
        id: Its id.
        node: The node that sent it, as whoever stored it said.
        command: The command it answers, ``None`` when mesh received the reply
            without having been told (``mesh dm listen``).
        stored_at: When it was stored, in UTC, to the second.
        parts: Its raw text, one item per message.
    """

    id: str
    node: NodeId
    command: DmCommand | None
    stored_at: datetime
    parts: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class NodeReplies:
    """The stored replies of one node.

    Attributes:
        replies: The replies, the oldest first.
        unusable: How many files of the node could not be read as a reply.
    """

    replies: tuple[StoredReply, ...]
    unusable: int


def until(replies: Sequence[StoredReply], now: float) -> tuple[StoredReply, ...]:
    """Leave out the replies dated in the future: when they came is not known.

    Args:
        replies: The replies.
        now: The time, in Unix seconds.
    """
    latest = now + CLOCK_SLACK_SECONDS
    return tuple(reply for reply in replies if reply.stored_at.timestamp() <= latest)


def _utc_now() -> datetime:
    return datetime.now(tz=UTC)


class ReplyStore:
    """The replies under one directory."""

    def __init__(self, directory: Path, *, clock: Callable[[], datetime] = _utc_now) -> None:
        """Initialize the store. Nothing is read or written until it is used.

        Args:
            directory: The directory, normally ``cache_dir / REPLIES_DIRNAME``.
            clock: Callable returning the current time, in UTC.
        """
        self._directory = directory
        self._clock = clock

    @property
    def directory(self) -> Path:
        """The store's directory.

        Returns:
            The constructor's ``directory``.
        """
        return self._directory

    def add(self, node: NodeId, command: DmCommand | None, parts: Sequence[str]) -> StoredReply:
        """Store a reply, then delete the oldest ones beyond the bounds.

        Args:
            node: The node that sent it.
            command: The command it answers, ``None`` when that is not known.
            parts: Its raw text, one item per message.

        Returns:
            The stored reply.

        Raises:
            DmReplyError: If the text is empty or too long; nothing is
                stored then.
            CacheError: If it could not be written.
        """
        if not any(part.strip() for part in parts):
            raise DmReplyError("The reply is empty.")
        if sum(map(len, parts)) > MAX_REPLY_SIZE:
            raise DmReplyError(f"The reply is longer than {MAX_REPLY_SIZE} characters.")
        now = self._clock().astimezone(UTC)
        document = {
            "version": REPLY_VERSION,
            "node_id": node.hex,
            "command": None if command is None else command.value,
            "parser": parse_reply(command, parts).parser,
            "parts": list(parts),
        }
        reply_id = self._create(f"{node.hex}-{now.strftime(_STAMP_FORMAT)}", document)
        sweep_temps(self._directory, now=now.timestamp())
        self._prune(node, keep=reply_id)
        return StoredReply(
            id=reply_id,
            node=node,
            command=command,
            stored_at=now.replace(microsecond=0),
            parts=tuple(parts),
        )

    def find(self, reply_id: str) -> StoredReply | None:
        """Read one reply.

        Args:
            reply_id: Its id. Text of any other form names no reply.

        Returns:
            The reply, ``None`` when there is none or it is unusable.
        """
        match = _ID_RE.fullmatch(reply_id)
        if match is None:
            return None
        document = read_json(self._path(reply_id), max_bytes=_MAX_FILE_BYTES, what=_WHAT)
        return _reply_from_json(document, match)

    def of_node(self, node: NodeId) -> NodeReplies:
        """Read every reply of one node.

        Args:
            node: The node.

        Returns:
            Its replies.
        """
        found = [self.find(reply_id) for reply_id in self._ids() if reply_id.startswith(node.hex)]
        replies = tuple(reply for reply in found if reply is not None)
        return NodeReplies(replies=replies, unusable=len(found) - len(replies))

    def _path(self, reply_id: str) -> Path:
        return self._directory / f"{reply_id}.json"

    def _create(self, stem: str, document: object) -> str:
        """Write a new file, numbered when others were stored in the same second."""
        for number in range(1, _MAX_SAME_SECOND + 1):
            reply_id = stem if number == 1 else f"{stem}-{number}"
            created = create_json(self._path(reply_id), document, what=_WHAT)
            if created:
                return reply_id
            if created is False:
                break
        raise CacheError(
            f"The reply could not be stored in {self._directory}.",
            path=str(self._directory),
            hint="Check that the directory can be written and the disk is not full.",
        )

    def _ids(self) -> list[str]:
        """List the ids of every reply file, the oldest first."""
        try:
            names = [path.stem for path in self._directory.iterdir() if path.suffix == ".json"]
        except OSError:
            return []
        matches = [match for name in names if (match := _ID_RE.fullmatch(name)) is not None]
        return [match[0] for match in sorted(matches, key=lambda m: (m[2], int(m[3] or 1), m[1]))]

    def _prune(self, node: NodeId, *, keep: str) -> None:
        """Delete the oldest replies beyond the bounds, never ``keep``."""
        others = [reply_id for reply_id in self._ids() if reply_id != keep]
        of_node = [reply_id for reply_id in others if reply_id.startswith(node.hex)]
        surplus = set(of_node[: max(0, len(of_node) + 1 - MAX_REPLIES_PER_NODE)])
        left = [reply_id for reply_id in others if reply_id not in surplus]
        surplus.update(left[: max(0, len(left) + 1 - MAX_REPLIES)])
        for reply_id in surplus:
            with contextlib.suppress(OSError):
                self._path(reply_id).unlink()


def _reply_from_json(document: object, match: re.Match[str]) -> StoredReply | None:
    """Build a reply from its file, ``None`` when that has another shape.

    Args:
        document: The decoded file.
        match: Its id, as matched by :data:`_ID_RE`.
    """
    if not isinstance(document, dict) or document.get("version") != REPLY_VERSION:
        return None
    parts = document.get("parts")
    command = document.get("command")
    if (
        document.get("node_id") != match[1]
        or "command" not in document
        or (command is not None and command not in list(DmCommand))
        or not isinstance(parts, list)
        or not parts
        or not all(isinstance(part, str) for part in parts)
        or sum(map(len, parts)) > MAX_REPLY_SIZE
    ):
        return None
    try:
        stored_at = datetime.strptime(match[2], _STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None
    return StoredReply(
        id=match[0],
        node=NodeId.from_hex(match[1]),
        command=None if command is None else DmCommand(command),
        stored_at=stored_at,
        parts=tuple(parts),
    )

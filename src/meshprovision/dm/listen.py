"""Which received packets are replies, and which of them belong together.

``mesh dm listen`` sees everything the gateway hands to a client: positions,
telemetry, channel chat, and texts that waited in the gateway's queue. Only a
private text that a node in the database sent to the gateway since listening
began, encrypted with the key recorded for that node, if there is one, is a
reply; :func:`ignore_reason` says why any other packet is not.

A reply may come as several messages and nothing in them says how many, so
:class:`ReplyCollector` takes what one node sends until it is quiet for
:data:`QUIET_SECONDS` as one reply.

Pure: no I/O and no clock; the caller passes the time.
"""

from __future__ import annotations

from collections.abc import Container, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Final

from meshprovision.nodeid import NodeId

__all__ = [
    "GROUP_SIZE",
    "QUIET_SECONDS",
    "IgnoreReason",
    "ReceivedPacket",
    "ReplyCollector",
    "ignore_reason",
]

QUIET_SECONDS: Final[float] = 20.0
"""How long a node must send nothing for its reply to be complete.

The pages of a captured ``!directs`` reply came 6 s apart."""

GROUP_SIZE: Final[int] = 8 * 1024
"""The characters after which a reply is taken as complete although more comes.

Half of what the store accepts, so a node that never stops loses nothing."""


class IgnoreReason(StrEnum):
    """Why a packet is no reply, as shown; the first that applies is used."""

    NOT_TEXT = "not text"
    NOT_PKI = "not PKI-encrypted"
    NOT_TO_GATEWAY = "not to the gateway"
    NOT_IN_DATABASE = "not from a database node"
    WRONG_KEY = "encrypted with another key than the recorded one"
    TOO_OLD = "received before listening began"
    NO_TIME = "without a receive time"


@dataclass(frozen=True, slots=True)
class ReceivedPacket:
    """What decides about one packet.

    Attributes:
        sender: The number of the node it is from.
        to: The number of the node it is to.
        rx_time: When the gateway received it, in epoch seconds by the
            gateway's clock; ``0`` when it did not know the time.
        pki_encrypted: Whether it came encrypted to the gateway's own key.
        text: Its text; ``None`` when it is no text message or the gateway
            could not decrypt it.
        public_key: The key it was encrypted with, as the gateway says; empty
            when it says none.
        packet_id: The id its sender gave it; ``0`` for none. Only ``mesh dm ask``
            looks at it.
    """

    sender: int
    to: int
    rx_time: int
    pki_encrypted: bool
    text: str | None
    public_key: bytes = field(default=b"", repr=False)
    packet_id: int = 0


def ignore_reason(
    packet: ReceivedPacket,
    *,
    gateway: NodeId,
    known: Container[int],
    keys: Mapping[int, bytes],
    since: float,
) -> IgnoreReason | None:
    """Say why a packet is not a reply.

    Args:
        packet: The packet.
        gateway: The node connected to.
        known: The numbers of the nodes in the database.
        keys: The public key recorded for each of them that has one, by number.
        since: When listening began, in epoch seconds. ``rx_time`` has whole
            seconds, so all of that second counts as after it.

    Returns:
        The first reason that applies, ``None`` for a reply.
    """
    if packet.text is None or not packet.text.strip():
        return IgnoreReason.NOT_TEXT
    if not packet.pki_encrypted:
        return IgnoreReason.NOT_PKI
    if packet.to != int(gateway):
        return IgnoreReason.NOT_TO_GATEWAY
    if packet.sender not in known:
        return IgnoreReason.NOT_IN_DATABASE
    if packet.public_key != keys.get(packet.sender, packet.public_key):
        return IgnoreReason.WRONG_KEY
    if not packet.rx_time:
        return IgnoreReason.NO_TIME
    if packet.rx_time < int(since):
        return IgnoreReason.TOO_OLD
    return None


@dataclass(slots=True)
class _Group:
    """The messages of one reply so far."""

    last: float
    parts: list[str] = field(default_factory=list)


class ReplyCollector:
    """The replies still coming in, one for each node."""

    def __init__(self) -> None:
        """Start without any."""
        self._groups: dict[NodeId, _Group] = {}

    def add(self, node: NodeId, text: str, *, now: float) -> None:
        """Add a message to the node's reply, or start one with it.

        Args:
            node: The node that sent it.
            text: The message.
            now: The time, of any clock that never goes back.
        """
        group = self._groups.setdefault(node, _Group(last=now))
        group.last = now
        group.parts.append(text)

    def due(self, *, now: float) -> tuple[NodeId, ...]:
        """Return the nodes whose reply is complete: quiet, or long enough.

        Args:
            now: The time, of the clock given to :meth:`add`.
        """
        return tuple(
            node
            for node, group in self._groups.items()
            if now - group.last >= QUIET_SECONDS or sum(map(len, group.parts)) >= GROUP_SIZE
        )

    def waiting(self) -> tuple[NodeId, ...]:
        """Return every node with a reply not closed yet."""
        return tuple(self._groups)

    def parts(self, node: NodeId) -> tuple[str, ...]:
        """Return the messages of the node's reply, in the order they came.

        Args:
            node: A node of :meth:`waiting`.
        """
        return tuple(self._groups[node].parts)

    def close(self, node: NodeId) -> None:
        """Forget the node's reply, once it is stored.

        Args:
            node: A node of :meth:`waiting`.
        """
        del self._groups[node]

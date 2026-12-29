"""What ``mesh dm ask --transmit`` checks on the gateway, and what it takes as the reply.

:func:`live_findings` compares the node mesh is connected to with the database: a mismatch
only refuses, it never changes a row, a contact or a key. :class:`Answer` decides which of
the packets the gateway hands over belong to the reply, and when to stop waiting.

A packet counts only when the asked node sent it to the gateway, encrypted with the key the
database records for it, after the command. Nothing in it says which command it answers, so
a private message a person at that node writes meanwhile counts too.

Pure: no I/O and no clock; the caller passes the time. Keys are compared, never shown.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from meshprovision.dm.listen import GROUP_SIZE
from meshprovision.dm.listen import QUIET_SECONDS as LISTEN_QUIET_SECONDS
from meshprovision.dm.parse import DmCommand, missing_pages, parse_reply
from meshprovision.remote.plan_types import DmLiveRefusalCode, Finding

if TYPE_CHECKING:
    from collections.abc import Sequence

    from meshprovision.dm.listen import ReceivedPacket
    from meshprovision.nodeid import NodeId

__all__ = [
    "CLOCK_TOLERANCE_SECONDS",
    "MAX_RETRANSMIT",
    "PAGES_EXTRA_SECONDS",
    "PAGE_QUIET_SECONDS",
    "QUIET_SECONDS",
    "Answer",
    "LiveGateway",
    "Outcome",
    "Peer",
    "Rejected",
    "live_findings",
    "says_installing",
    "says_none_running",
    "says_ok",
]

QUIET_SECONDS: Final[float] = 8.0
"""How long the node must send nothing for its reply to be complete, once some of it came."""

PAGE_QUIET_SECONDS: Final[float] = LISTEN_QUIET_SECONDS
"""How long to wait for the next page of a ``!directs`` reply known to have more.

The pages of a captured one came 6 s apart, over one link; over several, one page may take
much longer than another. Waiting costs no airtime, asking again does. ``mesh dm listen``
allows the same between the parts of one reply."""

PAGES_EXTRA_SECONDS: Final[float] = 3 * PAGE_QUIET_SECONDS
"""How long past the deadline the wait for pages may go on at most: 20 s for each of the three
pages charged. Without an end, a node that goes on sending pages would hold the gateway's
only connection for hours."""

CLOCK_TOLERANCE_SECONDS: Final[int] = 2
"""How far before the command a reply may be dated.

The receive time is by the gateway's clock, in whole seconds, and a direct neighbour answers
in under a second. A clock that is a moment behind must not lose such a reply."""

MAX_RETRANSMIT: Final[str] = "MAX_RETRANSMIT"
"""The routing error for "no acknowledgement came"; the reply may still come."""


_OK_RE: Final[re.Pattern[str]] = re.compile(r"\s*OK(?![A-Za-z0-9])")
_INSTALLING_RE: Final[re.Pattern[str]] = re.compile(r"\s*OK installing(?![A-Za-z0-9])")
_NONE_RUNNING: Final[str] = "NO seed running"


def says_ok(parts: Sequence[str]) -> bool:
    """Tell whether a node confirms a command that changes something.

    The one such answer captured, to ``!install``, begins ``OK installing``. Of any other
    text mesh does not know what it means, so it confirms nothing.

    Args:
        parts: The text of the answer, one item per message.

    Returns:
        ``True`` only when every message begins with the word ``OK``.
    """
    return bool(parts) and all(_OK_RE.match(part) for part in parts)


def says_installing(parts: Sequence[str]) -> bool:
    """Tell whether a node says that it installs the image it holds.

    Captured: ``OK installing, rebooting in a few seconds``.

    Args:
        parts: The text of the answer, one item per message.

    Returns:
        ``True`` only when every message begins with ``OK installing``.
    """
    return bool(parts) and all(_INSTALLING_RE.match(part) for part in parts)


def says_none_running(parts: Sequence[str]) -> bool:
    """Tell whether a node answers ``!seed stop`` with that it sends no image.

    Captured: ``NO seed running``, which is the whole message.

    Args:
        parts: The text of the answer, one item per message.

    Returns:
        ``True`` only when every message is that text.
    """
    return bool(parts) and all(part.strip() == _NONE_RUNNING for part in parts)


class Outcome(StrEnum):
    """How the command ended."""

    REPLY = "reply"
    NO_REPLY = "no_reply"
    NAK = "nak"
    NOT_SENT = "not_sent"


class Rejected(StrEnum):
    """Why a private text from the asked node is not taken as the reply, as shown."""

    NOT_PKI = "not PKI-encrypted"
    WRONG_KEY = "encrypted with another key than the recorded one"
    NO_TIME = "without a receive time"
    TOO_OLD = "received before the command was sent, by the gateway's clock"
    REPEATED = "delivered again"


@dataclass(frozen=True, slots=True)
class Peer:
    """A node and the public key the database records for it."""

    node: NodeId
    key: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class LiveGateway:
    """What the connected node says about itself and the node to ask.

    Attributes:
        number: Its node number, ``0`` when it does not say.
        key: Its public key, empty when it does not say.
        knows_target: Whether the node to ask is in its node list.
        target_key: The key it holds for that node, empty when none.
        queue_full: Whether it has no room for another packet to send.
    """

    number: int
    key: bytes = field(repr=False)
    knows_target: bool
    target_key: bytes = field(repr=False)
    queue_full: bool


def live_findings(live: LiveGateway, *, gateway: Peer, target: Peer) -> tuple[Finding, ...]:
    """Say what about the connected node forbids sending through it.

    Args:
        live: The connected node.
        gateway: The gateway named, as recorded.
        target: The node to ask, as recorded.

    Returns:
        The refusals, in report order. Of another node than the gateway nothing else is
        judged.
    """
    here, there = gateway.node.display, target.node.display
    if live.number != int(gateway.node):
        return (
            Finding(
                DmLiveRefusalCode.WRONG_GATEWAY,
                f"the connected device is !{live.number:08x}, not the gateway {here}; check "
                "--host (or --port, --ble-address) and --gateway.",
            ),
        )
    findings = []
    if live.key != gateway.key:
        findings.append(
            Finding(
                DmLiveRefusalCode.GATEWAY_KEY_MISMATCH,
                f"{here} does not hold the public key the database records for it, so {there} "
                "would not know it as an admin.",
            )
        )
    if not live.knows_target:
        findings.append(
            Finding(
                DmLiveRefusalCode.TARGET_UNKNOWN_TO_GATEWAY,
                f"{here} does not have {there} in its node list, so it cannot encrypt to it; "
                "wait until it has heard that node's node info.",
            )
        )
    elif live.target_key != target.key:
        held = "holds another public key" if live.target_key else "holds no public key"
        findings.append(
            Finding(
                DmLiveRefusalCode.TARGET_KEY_MISMATCH,
                f"{here} {held} for {there} than the database records; find out which one is "
                "right first. Nothing was changed.",
            )
        )
    if live.queue_full:
        findings.append(
            Finding(
                DmLiveRefusalCode.GATEWAY_QUEUE_FULL,
                f"{here} has no room for another packet to send; try again in a minute.",
            )
        )
    return tuple(findings)


class Answer:
    """The reply to one command, as it comes in."""

    def __init__(
        self,
        *,
        gateway: NodeId,
        target: Peer,
        sent_at: float,
        deadline: float,
        command: DmCommand | None = None,
    ) -> None:
        """Start without any part.

        Args:
            gateway: The node connected to.
            target: The node asked, and its recorded key.
            sent_at: When the command was sent, in epoch seconds.
            deadline: When to stop waiting, by the clock given to the methods.
            command: The command, as the reply to ``!directs`` says how many pages it has.
        """
        self._command = command
        self._last_page: float = 0.0
        self.missing_pages: tuple[int, ...] | None = None
        self.pages = 0  # how many the node says it has, the most it ever said
        self._gateway = gateway
        self._target = target
        self._earliest = int(sent_at) - CLOCK_TOLERANCE_SECONDS
        self._deadline = deadline
        self._last: float | None = None
        self._refused = False
        self._taken: set[int] = set()
        self.parts: list[str] = []
        self.rejected: Counter[Rejected] = Counter()
        self.nak: str | None = None
        self.acknowledged = False

    def add(self, packet: ReceivedPacket, *, now: float) -> None:
        """Take a packet as a part of the reply, or count why not.

        Packets that are no text to the gateway from the asked node are left alone.

        Args:
            packet: The packet.
            now: The time.
        """
        if (
            packet.text is None
            or not packet.text.strip()
            or packet.sender != int(self._target.node)
            or packet.to != int(self._gateway)
        ):
            return
        reason = self._reject(packet) or self._repeated_page(packet.text)
        if reason is not None:
            self.rejected[reason] += 1
            return
        if packet.packet_id:
            self._taken.add(packet.packet_id)
        self.parts.append(packet.text)
        self._last = now
        if self._command is DmCommand.DIRECTS:
            parsed = parse_reply(self._command, self.parts)
            missing = missing_pages(parsed)
            self.pages = max(self.pages, int(str(parsed.fields.get("pages", 0))))
            if missing != self.missing_pages:
                self.missing_pages, self._last_page = missing, now

    def _reject(self, packet: ReceivedPacket) -> Rejected | None:
        if not packet.pki_encrypted:
            return Rejected.NOT_PKI
        if packet.public_key != self._target.key:
            return Rejected.WRONG_KEY
        if not packet.rx_time:
            return Rejected.NO_TIME
        if packet.rx_time < self._earliest:
            return Rejected.TOO_OLD
        if packet.packet_id in self._taken:
            return Rejected.REPEATED
        return None

    def _repeated_page(self, text: str) -> Rejected | None:
        """Find a page that came before word for word: its new packet id says nothing new."""
        if self._command is not DmCommand.DIRECTS or text not in self.parts:
            return None
        is_page = missing_pages(parse_reply(self._command, [text])) is not None
        return Rejected.REPEATED if is_page else None

    def add_routing(self, sender: int, error: str) -> None:
        """Note what the mesh says about the command: delivered, or an error.

        An error the gateway itself reports means that the command never left it, except
        :data:`MAX_RETRANSMIT`. Any other one is not authenticated and may be wrong, so the
        wait goes on, and a reply still counts.

        Args:
            sender: The number of the node that says so.
            error: The name of the routing error, ``NONE`` for an acknowledgement.
        """
        if error == "NONE":
            self.acknowledged |= sender == int(self._target.node)
            return
        self.nak = error
        self._refused |= sender == int(self._gateway) and error != MAX_RETRANSMIT

    def remaining(self, *, now: float) -> float:
        """Return for how many seconds more to wait, ``0`` when it is over.

        The deadline is for the first part. A reply known to miss a page is waited for past
        it, by :data:`PAGES_EXTRA_SECONDS` at most, and one whose pages are all there is over
        at once.

        Args:
            now: The time.
        """
        if self._refused or self.missing_pages == () or sum(map(len, self.parts)) >= GROUP_SIZE:
            return 0.0
        end = self._deadline
        if self._last is not None:
            end = min(end, self._last + QUIET_SECONDS)
        if self.missing_pages:
            end = max(end, self._last_page + PAGE_QUIET_SECONDS)
            end = min(end, self._deadline + PAGES_EXTRA_SECONDS)
        return max(0.0, end - now)

    @property
    def never_left(self) -> bool:
        """Whether the gateway itself says that it did not send the command."""
        return self._refused and not self.parts

    @property
    def outcome(self) -> Outcome:
        """What came: a reply, else an error, else nothing."""
        if self.parts:
            return Outcome.REPLY
        return Outcome.NO_REPLY if self.nak is None else Outcome.NAK

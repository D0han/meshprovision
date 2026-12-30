"""Which received packets answer the requests of a probe, and what became of each request.

A packet counts only when the asked node sent it to the gateway and it names the id of one of
our requests, on the port of that request. The id is random and new for each request, so an
answer to somebody else, or one from before, cannot fit. That alone does not show who sent it:

- an answer encrypted to the gateway's key (telemetry, ``!ver``) must come under the key the
  database records for the node; under another key it is not used at all;
- a node info names the sender's key. Another key than the recorded one is a conflict: the
  node got a new key, or another device answers under its id. Nothing it says is used;
- node info and positions carry a signature when firmware 2.8 is set to sign them. The gateway
  checks it against the key that it holds itself, so it counts only when that was the recorded
  one before the first request. Without a signature, everybody who has the channel's key could
  have written them, and a relay may answer for the node from memory. :class:`Trust` says which
  it was.

An error counts from the gateway and the asked node only. One of the asked node is not proven
either, so an answer that still comes replaces it.

Pure: no I/O and no clock; the caller passes the time. Keys are compared, never shown.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Final

from meshprovision.dm.ask import MAX_RETRANSMIT, Answer, Peer, Rejected
from meshprovision.dm.ask import Outcome as TextOutcome
from meshprovision.dm.listen import ReceivedPacket
from meshprovision.dm.parse import DmCommand, ParsedReply, parse_reply
from meshprovision.probe.messages import Facts, UserFacts, port_of, read_answer
from meshprovision.remote.probe_plan import Encryption, ProbeKind

if TYPE_CHECKING:
    from collections.abc import Sequence

    from meshprovision.nodeid import NodeId

__all__ = [
    "Collector",
    "Ignored",
    "Outcome",
    "ProbeReply",
    "ProbeResult",
    "ReplyPacket",
    "Request",
    "Trust",
]

_MAX_HOPS: Final[int] = 7
_ACKNOWLEDGED: Final[str] = "NONE"
_DUTY_CYCLE_LIMIT: Final[str] = "DUTY_CYCLE_LIMIT"


class Outcome(StrEnum):
    """What became of one request."""

    ANSWERED = "answered"
    NO_ANSWER = "no_answer"
    REFUSED = "refused"  # the node or the gateway reported an error instead
    OTHER_KEY = "other_key"  # an answer came under, or names, another key than the recorded one
    NOT_SENT = "not_sent"


class Trust(StrEnum):
    """What shows that an answer is the asked node's own.

    Every answer has the right sender, port and request id. One of ``CHANNEL`` may state names,
    hardware, role and position, but never a public key.
    """

    KEY = "key"  # it was encrypted with the recorded key
    SIGNED = "signed"  # the gateway checked its signature against the recorded key
    CHANNEL = "channel"  # anybody with the channel's key could have sent it


class Ignored(StrEnum):
    """Why a packet that names one of our requests was not used, as shown."""

    OTHER_NODE = "from another node than the one asked"
    OTHER_PORT = "of another kind than was asked for"
    NOT_ENCRYPTED = "not encrypted to the gateway's key, though the request was"
    KEY_NOT_NAMED = "encrypted with a key the gateway does not name"
    REPEATED = "delivered again"
    UNREADABLE = "that could not be read"


@dataclass(frozen=True, slots=True)
class ReplyPacket:
    """What decides about one received packet.

    Attributes:
        text: The packet as the dm code sees it: sender, receiver, time, keys and text.
        port: Its port number, ``-1`` when the gateway could not decrypt it.
        payload: Its payload.
        request_id: The id of the packet it answers, ``0`` for none.
        error: For a routing result, the name of the error, ``NONE`` for an acknowledgement.
        is_signed: Whether the gateway checked its signature.
        hops: How many relays passed it on, ``None`` when it does not say.
        snr: How well the gateway heard it from the last relay, in dB, if known.
    """

    text: ReceivedPacket
    port: int
    payload: bytes = field(repr=False)
    request_id: int
    error: str | None
    is_signed: bool
    hops: int | None
    snr: float | None


@dataclass(frozen=True, slots=True)
class Request:
    """A request that was handed to the gateway.

    Attributes:
        kind: What it asks for.
        packet_id: Its id.
        encryption: Whose key it was encrypted with.
        sent_at: When, in Unix seconds.
        started: The same by the clock given to the methods of :class:`Collector`.
        deadline: When to stop waiting for it, by that clock.
    """

    kind: ProbeKind
    packet_id: int
    encryption: Encryption
    sent_at: float
    started: float
    deadline: float


@dataclass(frozen=True, slots=True)
class ProbeReply:
    """What became of one request.

    Attributes:
        kind: What was asked for.
        outcome: How it ended.
        reason: The error reported, or why it was not sent; ``""`` for none.
        is_acknowledged: Whether the node confirmed that it got the request.
        trip_seconds: From sending it to the first packet of the answer.
        hops: How many relays passed the answer on, if it says.
        snr: How well the gateway heard the answer, in dB, if known.
        trust: What shows that the answer is the node's own; ``None`` without one.
        at: When its first packet came, in Unix seconds by this computer's clock.
        facts: What the answer says, except for the version.
        texts: For the version, the raw text of each message.
        version: For the version, what mesh reads in them.
    """

    kind: ProbeKind
    outcome: Outcome
    reason: str = ""
    is_acknowledged: bool = False
    trip_seconds: float | None = None
    hops: int | None = None
    snr: float | None = None
    trust: Trust | None = None
    facts: Facts | None = None
    texts: tuple[str, ...] = ()
    version: ParsedReply | None = None
    at: float | None = None


@dataclass(frozen=True, slots=True)
class ProbeResult:
    """Everything a probe found out.

    Attributes:
        node: The node asked.
        gateway: The node it was asked through.
        replies: One entry for each request planned, in sending order.
        ignored: How many packets were not used, by reason.
        other_key: The key an answer came under or named instead of the recorded one, empty
            when there was none.
    """

    node: NodeId
    gateway: NodeId
    replies: tuple[ProbeReply, ...]
    ignored: Mapping[str, int] = field(default_factory=dict)
    other_key: bytes = field(default=b"", repr=False)

    @property
    def has_answer(self) -> bool:
        """Whether any request was answered by what is taken for the node itself."""
        return any(reply.outcome is Outcome.ANSWERED for reply in self.replies)

    def reply(self, kind: ProbeKind) -> ProbeReply | None:
        """Return what became of the request of a kind, ``None`` when it was not planned."""
        return next((reply for reply in self.replies if reply.kind is kind), None)


@dataclass(slots=True)
class _Open:
    """A request, what has come for it so far, and for ``!ver`` the collector of its texts."""

    request: Request
    reply: ProbeReply
    text: Answer | None = None
    is_final: bool = False


class Collector:
    """The answers to the requests of one probe, as they come in."""

    def __init__(self, *, gateway: NodeId, target: Peer, gateway_has_key: bool) -> None:
        """Start without any request.

        Args:
            gateway: The node connected to.
            target: The node asked, and its recorded key, empty when none is recorded.
            gateway_has_key: Whether the gateway held that key before the first request. Only
                then does a signature it checked say anything.
        """
        self._gateway = gateway
        self._gateway_has_key = gateway_has_key
        self._target = target
        self._open: dict[ProbeKind, _Open] = {}
        self.ignored: Counter[str] = Counter()
        self.other_key = b""
        self.is_gateway_spent = False  # it refuses to transmit: its own hour's airtime is used up

    def sent(self, request: Request) -> None:
        """Note a request that was handed over.

        Args:
            request: The request.
        """
        text = None
        if request.kind is ProbeKind.VERSION:
            text = Answer(
                gateway=self._gateway,
                target=self._target,
                sent_at=request.sent_at,
                deadline=request.deadline,
                command=DmCommand.VER,
            )
        blank = ProbeReply(request.kind, Outcome.NO_ANSWER)
        self._open[request.kind] = _Open(request, blank, text)

    def add(self, packet: ReplyPacket, *, now: float) -> None:
        """Take a packet as an answer, an error or an acknowledgement, or leave it alone.

        Args:
            packet: The packet.
            now: The time.
        """
        if packet.text.to != int(self._gateway):
            return
        found = self._asked_by(packet)
        if found is None:
            self._add_text(packet, now)
        elif packet.error is not None:
            self._add_error(found, packet.text.sender, packet.error)
        elif packet.text.sender != int(self._target.node):
            self.ignored[Ignored.OTHER_NODE] += 1
        elif found.text is not None:
            self._add_text(packet, now)
        else:
            self._add_answer(found, packet, now)

    def _asked_by(self, packet: ReplyPacket) -> _Open | None:
        if not packet.request_id:
            return None
        matching = (o for o in self._open.values() if o.request.packet_id == packet.request_id)
        return next(matching, None)

    def _add_error(self, found: _Open, sender: int, error: str) -> None:
        is_target = sender == int(self._target.node)
        is_gateway = sender == int(self._gateway)
        if not (is_target or is_gateway):
            return
        self.is_gateway_spent |= is_gateway and error == _DUTY_CYCLE_LIMIT
        if found.text is not None:
            found.text.add_routing(sender, error)
            return
        reply = found.reply
        if error == _ACKNOWLEDGED:
            if is_target:
                found.reply = replace(reply, is_acknowledged=True)
        elif reply.outcome is Outcome.NO_ANSWER:
            if error == MAX_RETRANSMIT and is_gateway:  # the answer may still come
                found.reply = replace(reply, reason=error)
            else:
                found.reply = replace(
                    reply, outcome=Outcome.REFUSED, reason=error, is_acknowledged=is_target
                )
                found.is_final = True

    def _add_text(self, packet: ReplyPacket, now: float) -> None:
        """Give a text to the collector of ``mesh dm ask``: nothing in it says what it answers."""
        found = self._open.get(ProbeKind.VERSION)
        if found is None or found.text is None:
            return
        answer, before = found.text, len(found.text.parts)
        wrong = answer.rejected[Rejected.WRONG_KEY]
        answer.add(packet.text, now=now)
        if answer.rejected[Rejected.WRONG_KEY] > wrong:
            self.other_key = self.other_key or packet.text.public_key
        if before == 0 and answer.parts:
            found.reply = replace(
                found.reply,
                trip_seconds=now - found.request.started,
                hops=packet.hops,
                snr=packet.snr,
                at=_wall_time(found.request, now),
            )

    def _add_answer(self, found: _Open, packet: ReplyPacket, now: float) -> None:
        reason = self._why_not(found, packet)
        if reason is not None:
            self.ignored[reason] += 1
            return
        target, kind = self._target, found.request.kind
        facts = read_answer(
            kind, packet.payload, target=int(target.node), gateway=int(self._gateway)
        )
        if facts is None:
            self.ignored[Ignored.UNREADABLE] += 1
            return
        named = facts.public_key if isinstance(facts, UserFacts) else b""
        other = self._other_key(packet, named)
        found.is_final = True
        base = ProbeReply(
            kind,
            Outcome.ANSWERED,
            is_acknowledged=True,
            trip_seconds=now - found.request.started,
            hops=packet.hops,
            snr=packet.snr,
            at=_wall_time(found.request, now),
        )
        if other:
            self.other_key = self.other_key or other
            found.reply = replace(base, outcome=Outcome.OTHER_KEY)
        else:
            found.reply = replace(base, facts=facts, trust=self._trust(packet))

    def _why_not(self, found: _Open, packet: ReplyPacket) -> Ignored | None:
        if packet.port != port_of(found.request.kind):
            return Ignored.OTHER_PORT
        if found.reply.outcome in (Outcome.ANSWERED, Outcome.OTHER_KEY):
            return Ignored.REPEATED
        if packet.text.pki_encrypted:
            is_named = bool(packet.text.public_key) or not self._target.key
            return None if is_named else Ignored.KEY_NOT_NAMED
        was_encrypted = found.request.encryption is Encryption.NODE_KEY
        return Ignored.NOT_ENCRYPTED if was_encrypted else None

    def _other_key(self, packet: ReplyPacket, named: bytes) -> bytes:
        """Return the key that shows another device or a new key, empty when nothing does."""
        recorded = self._target.key
        if not recorded:
            return b""
        if packet.text.pki_encrypted and packet.text.public_key != recorded:
            return packet.text.public_key
        return named if named and named != recorded else b""

    def _trust(self, packet: ReplyPacket) -> Trust:
        if not self._target.key:
            return Trust.CHANNEL
        if packet.text.pki_encrypted:
            return Trust.KEY
        return Trust.SIGNED if packet.is_signed and self._gateway_has_key else Trust.CHANNEL

    def remaining(self, kind: ProbeKind, *, now: float) -> float:
        """Return for how many seconds more to wait for an answer, ``0`` when it is over.

        A key conflict ends the wait: nothing more is asked then.

        Args:
            kind: What was asked for.
            now: The time.
        """
        found = self._open[kind]
        if found.is_final or self.other_key:
            return 0.0
        if found.text is not None:
            return found.text.remaining(now=now)
        return max(0.0, found.request.deadline - now)

    def replies(self, unsent: Mapping[ProbeKind, str]) -> tuple[ProbeReply, ...]:
        """Return what became of every request, in sending order.

        Args:
            unsent: Why each request that was planned and not sent was not.
        """
        return tuple(
            _finished(self._open[kind])
            if kind in self._open
            else ProbeReply(kind, Outcome.NOT_SENT, reason=unsent[kind])
            for kind in ProbeKind
            if kind in self._open or kind in unsent
        )

    def texts(self) -> list[str]:
        """Return what has come of the answer to ``!ver`` so far."""
        found = self._open.get(ProbeKind.VERSION)
        return [] if found is None or found.text is None else found.text.parts

    def ignored_counts(self) -> dict[str, int]:
        """Return how many packets were not used, by reason, texts of the node included."""
        found = self._open.get(ProbeKind.VERSION)
        texts = Counter[str]() if found is None or found.text is None else found.text.rejected
        return {str(why): count for why, count in (*self.ignored.items(), *texts.items()) if count}


def _wall_time(request: Request, now: float) -> float:
    """Return the time in Unix seconds for one by the clock of the collector."""
    return request.sent_at + now - request.started


def _finished(found: _Open) -> ProbeReply:
    """Return a request's reply, for ``!ver`` read from its texts."""
    answer = found.text
    if answer is None:
        return found.reply
    parts: Sequence[str] = answer.parts
    if parts:
        return replace(
            found.reply,
            outcome=Outcome.ANSWERED,
            is_acknowledged=True,
            trust=Trust.KEY,
            texts=tuple(parts),
            version=parse_reply(DmCommand.VER, parts),
        )
    outcome = Outcome.NO_ANSWER
    if answer.rejected[Rejected.WRONG_KEY]:
        outcome = Outcome.OTHER_KEY
    elif answer.outcome is TextOutcome.NAK and answer.nak != MAX_RETRANSMIT:
        outcome = Outcome.REFUSED
    return replace(
        found.reply,
        outcome=outcome,
        reason=answer.nak or "",
        is_acknowledged=answer.acknowledged,
    )

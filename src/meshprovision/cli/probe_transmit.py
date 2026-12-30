"""The sending half of ``mesh probe --transmit``: a few questions, each once, over a gateway.

Besides :mod:`meshprovision.cli.dm_transmit` the only module that puts a packet on the mesh.
It works in the same order and with the same parts:

1. connect to the gateway, compare it with the database, and plan the probe again with the
   gateway's own region, preset and hop limit;
2. charge the whole probe to the airtime journal, under its lock. The charge is never taken
   back; when it cannot be written, nothing is sent;
3. hand over one request with one ``sendData``, and wait for its answer before the next one.
   Nothing is sent over a connection the library made again since step 1, and nothing more
   once an answer shows another key than the recorded one;
4. store an answer to ``!ver`` as ``mesh dm ask`` does, and disconnect.

Several nodes are asked over one connection, one after the other, :data:`PAUSE_SECONDS` apart.
Each is checked and charged by itself just before it is asked, so one that is never reached costs
nothing; before the first of them the whole run is checked against the hour's share once more.
What the gateway says against one node leaves that one out; anything else ends the run.

No request is repeated by mesh. The firmware repeats one nobody acknowledged by itself, which
the estimate includes. The library's own ``sendPosition``, ``sendTelemetry`` and
``sendTraceRoute`` are not used: they print, wait and end the process on an error. No request
is an admin message, and the database is not opened here. No key is logged or printed.
"""

from __future__ import annotations

import dataclasses
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from meshprovision.cli.dm_listen import received_packet
from meshprovision.cli.gateway_link import (
    Link,
    read_gateway,
    routing_error,
    with_live_settings,
)
from meshprovision.cli.probe_run import (
    IN_DOUBT,
    INTERRUPTED,
    ProbeRequest,
    ProbeRun,
    ProbeSession,
)
from meshprovision.cli.signals import terminate_as_interrupt
from meshprovision.cli.transport import TransportOptions, connected_with_progress, resolve_backend
from meshprovision.datasources.json_store import make_private_dirs
from meshprovision.db.locking import exclusive_lock
from meshprovision.dm.airtime import JOURNAL_FILENAME, read_journal, write_journal
from meshprovision.dm.ask import LiveGateway, live_findings
from meshprovision.errors import ConnectionFailedError, DbError
from meshprovision.probe.collect import Collector, ReplyPacket, Request
from meshprovision.probe.messages import own_user, port_of, request_payload
from meshprovision.provisioning.fromradio_capture import MAX_PACKETS, collect_packets
from meshprovision.remote.dm_plan import AirtimeCharge, DmInputs, with_charge
from meshprovision.remote.plan_types import (
    DmLiveRefusalCode,
    DmRefusalCode,
    Finding,
    ProbeRefusalCode,
    RefusalCode,
)
from meshprovision.remote.probe_group import PAUSE_SECONDS, plan_group
from meshprovision.remote.probe_plan import (
    Encryption,
    ProbeKind,
    ProbePacket,
    ProbePlan,
    plan_probe,
)
from meshprovision.remote.probe_render import KIND_NAMES

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from pathlib import Path

    from meshtastic.mesh_interface import MeshInterface
    from meshtastic.protobuf import mesh_pb2

    from meshprovision.cli.common import CliContext
    from meshprovision.provisioning.fromradio_capture import PacketLog

__all__ = ["transmit_probe"]

_POLL_SECONDS: Final[float] = 0.5
_LOCK_SECONDS: Final[float] = 5.0
"""How long to wait for another run's journal write, which takes milliseconds."""

_NO_OWN_RECORD: Final[str] = (
    "the gateway's own node info is not complete, and a request without it could blank the "
    "gateway's name on the asked node"
)
_OTHER_KEY: Final[str] = "an answer came with another key than the recorded one"
_LINK_LOST: Final[str] = "the connection to the gateway was lost or made again"
_GATEWAY_SPENT: Final[str] = (
    "the gateway refuses to transmit: it has used up the airtime the region allows it in an hour"
)
_ABOUT_THE_NODE: Final[frozenset[StrEnum]] = frozenset(
    {
        ProbeRefusalCode.NOTHING_TO_ASK,
        RefusalCode.DESTINATION_BUSY,
        DmRefusalCode.TOO_SOON,
        DmLiveRefusalCode.TARGET_UNKNOWN_TO_GATEWAY,
        DmLiveRefusalCode.TARGET_KEY_MISMATCH,
    }
)
"""What the gateway or the journal may say against one node while the others can be asked. Any
other refusal holds for all of them."""


@contextmanager
def _told_on_interrupt(
    ctx: CliContext, session: ProbeSession, cache_dir: Path, tell: Callable[[ProbeSession], None]
) -> Iterator[None]:
    """On an interrupt, store and show what had come and say what was sent and charged."""
    try:
        yield
    except KeyboardInterrupt:
        session.store_versions(ctx, cache_dir)
        run = session.current
        if run is not None:
            if run.is_charged and run.plan is not None:
                more = ", and one more may have" if run.is_sending else ""
                whose = "" if session.is_single else f" to {run.plan.destination}"
                ctx.warn(
                    f"{run.sent} of {len(run.plan.packets)} request(s){whose} went out{more}. The "
                    "whole probe stays charged to the airtime journal."
                )
            run.name_unsent(INTERRUPTED)
        tell(session)
        raise


def transmit_probe(
    ctx: CliContext,
    requests: Sequence[ProbeRequest],
    options: TransportOptions,
    *,
    on_interrupt: Callable[[ProbeSession], None],
) -> ProbeSession:
    """Send the requests to each node through the gateway and collect the answers.

    Args:
        ctx: The shared CLI context.
        requests: One probe for each node, all through one gateway, which no offline rule refuses.
        options: How to reach the gateway.
        on_interrupt: Shows what had come when the run is interrupted, once disconnected.

    Returns:
        The runs: the ``result`` of one is ``None`` when the connected gateway refused it or it
        was not reached.

    Raises:
        ConnectionFailedError: If the gateway cannot be reached, or the connection fails
            before any request was sent.
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP; the charge stays.
    """
    cache_dir = ctx.trusted_cache_dir(create=True)
    backend = resolve_backend(ctx, options)
    session = ProbeSession(tuple(ProbeRun(request) for request in requests))
    with (
        collect_packets() as packets,
        terminate_as_interrupt(),
        _told_on_interrupt(ctx, session, cache_dir, on_interrupt),
        connected_with_progress(ctx, backend) as iface,
    ):
        link = Link(iface, packets)
        if not session.is_single:
            session.refusals = _refusals_together(iface, session, cache_dir)
        if not session.refusals:
            try:
                _ask_each(ctx, iface, packets, session, cache_dir, link=link)
            finally:
                session.store_versions(ctx, cache_dir)
    return session


def _ask_each(
    ctx: CliContext,
    iface: MeshInterface,
    packets: PacketLog,
    session: ProbeSession,
    cache_dir: Path,
    *,
    link: Link,
) -> None:
    """Ask one node after the other, and end the run when the gateway cannot go on.

    Raises:
        ConnectionFailedError: If the connection fails before any request was sent.
    """
    before: ProbeRun | None = None
    for run in session.runs:
        if before is not None:
            node = run.request.target.node.display
            ctx.info(f"Pausing for {PAUSE_SECONDS} s before {node} is asked...")
            _pause(packets, before)
            before.store_version(ctx, cache_dir)
        session.current = run
        try:
            plan = run.plan = _check_and_charge(iface, run, cache_dir, link=link)
            if not plan.refusals:
                ended = _ask_all(ctx, iface, packets, run, plan, link=link)
                before = run
        except ConnectionFailedError as exc:
            if not session.has_sent:
                raise
            run.name_unsent(_LINK_LOST)
            session.stopped = exc.message
            return
        if not session.is_single:
            session.current = None
        against = [found for found in plan.refusals if found.code not in _ABOUT_THE_NODE]
        if against:
            session.stopped = against[0].message
            return
        if not plan.refusals and ended:
            session.stopped = ended
            return


def _pause(packets: PacketLog, run: ProbeRun) -> None:
    """Send nothing for a while; an answer that still comes counts for the node asked last."""
    until = time.monotonic() + PAUSE_SECONDS
    while (left := until - time.monotonic()) > 0:
        message = packets.take(timeout=min(_POLL_SECONDS, left))
        if message is not None and run.collector is not None:
            run.collector.add(_reply_packet(message), now=time.monotonic())


@dataclass(frozen=True, slots=True)
class _Facts:
    """What a probe goes by once the gateway is connected.

    Attributes:
        request: What is to be asked.
        inputs: The facts with the gateway's own radio settings.
        findings: What the gateway says against it.
        no_key: Why the gateway cannot encrypt to the node, ``None`` when it can.
        gateway_key: The key it has for the node.
        heard_at: When it last heard the node by radio, in Unix seconds, if it says.
    """

    request: ProbeRequest
    inputs: DmInputs
    findings: tuple[Finding, ...]
    no_key: Finding | None
    gateway_key: bytes = field(repr=False)
    heard_at: int | None

    def plan(self, journal: tuple[AirtimeCharge, ...] | None, now: float) -> ProbePlan:
        """Plan the probe with the journal as it is now."""
        plan = plan_probe(
            dataclasses.replace(self.inputs, journal=journal, now=now),
            self.request.kinds,
            version=self.request.version,
            may_drop_version=self.request.may_drop_version,
            no_key=self.no_key,
            no_node_info=self.request.no_node_info,
        )
        return dataclasses.replace(plan, refusals=(*plan.refusals, *self.findings))


def _read_facts(iface: MeshInterface, request: ProbeRequest) -> _Facts:
    live = read_gateway(iface, request.target)
    findings, no_key = _judge(live, request)
    inputs = request.inputs
    if not any(finding.code is DmLiveRefusalCode.WRONG_GATEWAY for finding in findings):
        inputs = with_live_settings(iface, inputs)
    return _Facts(request, inputs, findings, no_key, live.target_key, live.target_heard_at)


def _refusals_together(
    iface: MeshInterface, session: ProbeSession, cache_dir: Path
) -> tuple[Finding, ...]:
    """Check the whole run against the hour's share, as the connected gateway is set.

    A node the gateway speaks against is not asked, so it costs nothing. What speaks against
    the gateway itself is found again before the first node.
    """
    journal, now = read_journal(cache_dir), time.time()
    plans = [_read_facts(iface, run.request).plan(journal, now) for run in session.runs]
    asked = [
        plan for plan in plans if not any(found.code in _ABOUT_THE_NODE for found in plan.refusals)
    ]
    if not asked:
        return ()
    return plan_group(asked[0].gateway, asked).refusals


def _check_and_charge(
    iface: MeshInterface, run: ProbeRun, cache_dir: Path, *, link: Link
) -> ProbePlan:
    """Plan the probe as the connected gateway is set, and charge it to the journal.

    Returns:
        The plan. Without a refusal it is charged.

    Raises:
        ConnectionFailedError: If the connection is gone, or was made again meanwhile.
    """
    link.require_same(charged=False)
    facts = _read_facts(iface, run.request)
    run.gateway_key = facts.gateway_key
    run.heard_ago = None if facts.heard_at is None else time.time() - facts.heard_at
    journal, now = run.request.inputs.journal, run.request.inputs.now
    journal_path = cache_dir / JOURNAL_FILENAME
    try:
        make_private_dirs(journal_path.parent)
        with exclusive_lock(journal_path, timeout=_LOCK_SECONDS):
            now, journal = time.time(), read_journal(cache_dir)
            plan = facts.plan(journal, now)
            if plan.refusals or plan.estimate is None or journal is None:
                return plan
            link.require_same(charged=False)
            seconds = plan.estimate.ledger.relay_seconds
            charge = AirtimeCharge(now, plan.destination, seconds)
            run.plan, run.is_charged = plan, True  # for an interrupt: it may be there
            if write_journal(cache_dir, with_charge(journal, charge)):
                return plan
    except (OSError, DbError):
        pass  # said below: whatever went wrong, the charge is not known to be written
    run.is_charged = False
    unwritten = Finding(
        DmLiveRefusalCode.JOURNAL_NOT_WRITTEN,
        f"the airtime journal ({journal_path}) cannot be written, and a probe that is not "
        "charged is not sent; check that the directory can be written and the disk is not full.",
    )
    plan = facts.plan(journal, now)
    return dataclasses.replace(plan, refusals=(*plan.refusals, unwritten))


def _judge(live: LiveGateway, request: ProbeRequest) -> tuple[tuple[Finding, ...], Finding | None]:
    """Say what about the gateway forbids the probe, and what only keeps it from encrypting.

    A gateway without a key for the node can still ask what goes out under the channel's key.
    One with another key than the recorded one is a conflict to be looked into first. With no
    recorded key there is nothing to compare.
    """
    about_key = (
        DmLiveRefusalCode.TARGET_UNKNOWN_TO_GATEWAY,
        DmLiveRefusalCode.TARGET_KEY_MISMATCH,
    )
    refusals, no_key = [], None
    for finding in live_findings(live, gateway=request.gateway, target=request.target):
        if finding.code not in about_key or (live.target_key and request.target.key):
            refusals.append(finding)
        elif not live.target_key:
            no_key = finding
    return tuple(refusals), no_key


def _ask_all(
    ctx: CliContext,
    iface: MeshInterface,
    packets: PacketLog,
    run: ProbeRun,
    plan: ProbePlan,
    *,
    link: Link,
) -> str:
    """Send the charged requests one after the other, each once its forerunner is over.

    Returns:
        Why no other node can be asked over this connection, ``""`` when it can.

    Raises:
        ConnectionFailedError: If the connection was made again before the first request, or
            fails while that is sent.
    """
    gateway = run.request.gateway
    _drop_older(packets)
    collector = run.collector = Collector(
        gateway=gateway.node,
        target=run.request.target,
        gateway_has_key=bool(run.gateway_key),
    )
    entry = (iface.nodesByNum or {}).get(int(gateway.node)) or {}
    user = own_user(entry, key=gateway.key)
    run.unsent = {packet.kind: "" for packet in plan.packets}
    ended = ""
    for packet in plan.packets:
        payload = request_payload(packet.kind, user=user, entry=entry, now=time.time())
        why = _OTHER_KEY if collector.other_key else ended
        if why or payload is None:
            run.unsent[packet.kind] = why or _NO_OWN_RECORD
            continue
        try:
            wait = _send(iface, packet, payload, run, collector, link=link)
        except ConnectionFailedError:
            if not run.sent:
                raise
            ended = _LINK_LOST
            run.unsent[packet.kind] = IN_DOUBT if run.is_sending else _LINK_LOST
            continue
        ctx.info(f"Asked for {KIND_NAMES[packet.kind]}. Waiting up to {wait:.0f} s...")
        _wait(packets, collector, packet.kind)
        ended = _GATEWAY_SPENT if collector.is_gateway_spent else ""
    run.is_link_lost = ended == _LINK_LOST or not link.is_same
    if ended == _LINK_LOST or link.made_again:
        ended = _LINK_LOST
        ctx.warn(
            "The connection to the gateway was made again meanwhile: another program may be "
            "connected to it, or it restarted. An answer may have gone to that program."
        )
    return ended


def _drop_older(packets: PacketLog) -> None:
    """Drop what is already here: it was received before the first request."""
    for _ in range(MAX_PACKETS):
        if packets.take(timeout=0) is None:
            return


def _send(
    iface: MeshInterface,
    packet: ProbePacket,
    payload: bytes,
    run: ProbeRun,
    collector: Collector,
    *,
    link: Link,
) -> float:
    """Hand one request to the gateway, once.

    Returns:
        For how many seconds to wait for the answer at most.

    Raises:
        ConnectionFailedError: If the connection is not the checked one any more: the request
            is not sent then. Also if the library fails; it is not tried again.
    """
    link.require_same(charged=True)
    target = run.request.target
    wait = run.request.wait or packet.wait_seconds or 0.0
    sent_at, started = time.time(), time.monotonic()
    run.is_sending = True
    try:
        message = iface.sendData(
            payload,
            destinationId=int(target.node),
            portNum=port_of(packet.kind),
            wantAck=True,
            **_send_options(packet, target.key),
        )
    except Exception as exc:
        raise ConnectionFailedError(
            f"The connection to the gateway failed while {KIND_NAMES[packet.kind]} was being "
            f"asked for ({type(exc).__name__}). It may have been sent, and the probe stays "
            "charged to the airtime journal.",
            hint="It is not sent again.",
        ) from exc
    finally:
        # A packet the library has not written yet must not go out later.
        iface.queue.clear()
    run.is_sending = False
    run.sent += 1
    if packet.kind is ProbeKind.NODE_INFO:
        run.node_info_at = sent_at
    del run.unsent[packet.kind]
    collector.sent(
        Request(packet.kind, int(message.id), packet.encryption, sent_at, started, started + wait)
    )
    return wait


def _send_options(packet: ProbePacket, key: bytes) -> dict[str, Any]:
    """Return how the request is encrypted, and whether the firmware is told to answer it."""
    encrypted = packet.encryption is Encryption.NODE_KEY
    return {
        **({"pkiEncrypted": True, "publicKey": key} if encrypted else {}),
        **({} if packet.kind is ProbeKind.VERSION else {"wantResponse": True}),
    }


def _wait(packets: PacketLog, collector: Collector, kind: ProbeKind) -> None:
    """Take what the gateway hands over until the request is answered or its time is up."""
    while (left := collector.remaining(kind, now=time.monotonic())) > 0:
        message = packets.take(timeout=min(_POLL_SECONDS, left))
        if message is not None:
            collector.add(_reply_packet(message), now=time.monotonic())


def _is_signed(message: mesh_pb2.MeshPacket) -> bool:
    """Say whether the packet carries a signature the node proved, ``False`` when unknown.

    An older ``meshtastic`` library than the pinned one has no such field on a packet; what
    cannot be told is not claimed as signed.
    """
    return bool(getattr(message, "xeddsa_signed", False))


def _reply_packet(message: mesh_pb2.MeshPacket) -> ReplyPacket:
    """Reduce a packet to what decides about it."""
    is_readable = message.WhichOneof("payload_variant") == "decoded"
    request_id = message.decoded.request_id if is_readable else 0
    came = message.hop_start - message.hop_limit
    is_heard = bool(message.rx_snr or message.rx_rssi)
    return ReplyPacket(
        text=received_packet(message),
        port=message.decoded.portnum if is_readable else -1,
        payload=message.decoded.payload if is_readable else b"",
        request_id=request_id,
        error=routing_error(message, request_id) if request_id else None,
        is_signed=_is_signed(message),
        hops=came if message.hop_start and 0 <= came <= message.hop_start else None,
        snr=round(message.rx_snr, 2) if is_heard else None,
    )

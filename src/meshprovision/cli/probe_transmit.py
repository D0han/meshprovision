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
from typing import TYPE_CHECKING, Any, Final

from meshprovision.cli.dm_listen import received_packet
from meshprovision.cli.dm_seed_log import note_finish
from meshprovision.cli.dm_transmit import (
    _Link,
    _read_gateway,
    _routing_error,
    _with_live_settings,
)
from meshprovision.cli.signals import terminate_as_interrupt
from meshprovision.cli.transport import TransportOptions, connected_with_progress, resolve_backend
from meshprovision.datasources.json_store import make_private_dirs
from meshprovision.db.locking import exclusive_lock
from meshprovision.dm.airtime import JOURNAL_FILENAME, read_journal, write_journal
from meshprovision.dm.ask import LiveGateway, Peer, live_findings
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import CacheError, ConnectionFailedError, DbError
from meshprovision.probe.collect import Collector, ProbeResult, ReplyPacket, Request
from meshprovision.probe.messages import own_user, port_of, request_payload
from meshprovision.provisioning.fromradio_capture import MAX_PACKETS, collect_packets
from meshprovision.remote.dm_plan import AirtimeCharge, DmInputs, with_charge
from meshprovision.remote.plan_types import DmLiveRefusalCode, Finding
from meshprovision.remote.probe_plan import (
    Encryption,
    ProbeKind,
    ProbePacket,
    ProbePlan,
    plan_probe,
)
from meshprovision.remote.probe_render import KIND_NAMES

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from pathlib import Path

    from meshtastic.mesh_interface import MeshInterface
    from meshtastic.protobuf import mesh_pb2

    from meshprovision.cli.common import CliContext
    from meshprovision.dm.store import StoredReply
    from meshprovision.provisioning.fromradio_capture import PacketLog

__all__ = ["ProbeRequest", "ProbeRun", "transmit_probe"]

_POLL_SECONDS: Final[float] = 0.5
_LOCK_SECONDS: Final[float] = 5.0
"""How long to wait for another run's journal write, which takes milliseconds."""

_NO_OWN_RECORD: Final[str] = (
    "the gateway's own node info is not complete, and a request without it could blank the "
    "gateway's name on the asked node"
)
_OTHER_KEY: Final[str] = "an answer came with another key than the recorded one"
_LINK_LOST: Final[str] = "the connection to the gateway was lost or made again"
_IN_DOUBT: Final[str] = "the connection failed while it was handed over; it may have been sent"
_INTERRUPTED: Final[str] = "mesh was interrupted"


@dataclass(frozen=True, slots=True)
class ProbeRequest:
    """A probe that no offline rule refuses.

    Attributes:
        inputs: What it was planned from, the facts for ``!ver``.
        kinds: What to ask for besides the version.
        version: Whether to ask ``!ver``; ``None`` for a recorded build with LoRaOTA only.
        gateway: The gateway and its recorded key.
        target: The node to ask and its recorded key, empty when none is recorded.
        wait: How long to wait for each answer at most, ``None`` for the model's deadline.
    """

    inputs: DmInputs
    kinds: tuple[ProbeKind, ...]
    version: bool | None
    gateway: Peer
    target: Peer
    wait: float | None


@dataclass(slots=True)
class ProbeRun:
    """What has happened so far, also when an interrupt ends the run.

    Attributes:
        request: What was to be asked.
        plan: The plan as the gateway is set, once connected.
        is_charged: Whether the journal has the charge, or may have it.
        collector: What came, once the first request is about to go out.
        sent: How many requests were handed over.
        is_sending: Whether one more is being handed over, or may have been when that failed.
        unsent: Why each of the others was not.
        stored: The answer to ``!ver``, once it is stored.
        failure: Why it could not be stored.
        gateway_key: The key the gateway held for the node before the first request, empty
            for none; one other than the recorded one refuses the probe.
    """

    request: ProbeRequest
    plan: ProbePlan | None = None
    is_charged: bool = False
    collector: Collector | None = None
    sent: int = 0
    is_sending: bool = False
    unsent: dict[ProbeKind, str] = field(default_factory=dict)
    stored: StoredReply | None = None
    failure: CacheError | None = None
    gateway_key: bytes = field(default=b"", repr=False)

    @property
    def result(self) -> ProbeResult | None:
        """What the probe found out, ``None`` while it was not allowed to begin."""
        if self.collector is None:
            return None
        return ProbeResult(
            node=self.request.target.node,
            gateway=self.request.gateway.node,
            replies=self.collector.replies(self.unsent),
            ignored=self.collector.ignored_counts(),
            other_key=self.collector.other_key,
        )

    def name_unsent(self) -> None:
        """After an interrupt, say of each request that did not go out why."""
        waiting = [kind for kind, reason in self.unsent.items() if not reason]
        for place, kind in enumerate(waiting):
            is_in_doubt = self.is_sending and place == 0
            self.unsent[kind] = _IN_DOUBT if is_in_doubt else _INTERRUPTED

    def store_version(self, ctx: CliContext, cache_dir: Path) -> None:
        """Store what has come of the answer to ``!ver``, unless that was done or tried."""
        texts = [] if self.collector is None else self.collector.texts()
        if not texts or self.stored or self.failure:
            return
        try:
            store = ReplyStore(cache_dir / REPLIES_DIRNAME)
            self.stored = store.add(self.request.target.node, DmCommand.VER, texts)
        except CacheError as exc:
            self.failure = exc
        else:
            note_finish(ctx, cache_dir, self.stored)


@contextmanager
def _told_on_interrupt(
    ctx: CliContext, run: ProbeRun, cache_dir: Path, tell: Callable[[ProbeRun], None]
) -> Iterator[None]:
    """On an interrupt, store and show what had come and say what was sent and charged."""
    try:
        yield
    except KeyboardInterrupt:
        run.store_version(ctx, cache_dir)
        if run.is_charged and run.plan is not None:
            more = ", and one more may have" if run.is_sending else ""
            ctx.warn(
                f"{run.sent} of {len(run.plan.packets)} request(s) went out{more}. The whole "
                "probe stays charged to the airtime journal."
            )
        run.name_unsent()
        tell(run)
        raise


def transmit_probe(
    ctx: CliContext,
    request: ProbeRequest,
    options: TransportOptions,
    *,
    on_interrupt: Callable[[ProbeRun], None],
) -> ProbeRun:
    """Send the requests of a probe through the gateway and collect the answers.

    Args:
        ctx: The shared CLI context.
        request: The probe, which no offline rule refuses.
        options: How to reach the gateway.
        on_interrupt: Shows what had come when the run is interrupted, once disconnected.

    Returns:
        The run: its ``result`` is ``None`` when the connected gateway refused the probe, and
        its plan says why.

    Raises:
        ConnectionFailedError: If the gateway cannot be reached, or the connection fails
            before anything was answered.
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP; the charge stays.
    """
    cache_dir = ctx.trusted_cache_dir(create=True)
    backend = resolve_backend(ctx, options)
    run = ProbeRun(request)
    with (
        collect_packets() as packets,
        terminate_as_interrupt(),
        _told_on_interrupt(ctx, run, cache_dir, on_interrupt),
        connected_with_progress(ctx, backend) as iface,
    ):
        link = _Link(iface, packets)
        plan = run.plan = _check_and_charge(iface, run, cache_dir, link=link)
        if not plan.refusals:
            try:
                _ask_all(ctx, iface, packets, run, plan, link=link)
            finally:
                run.store_version(ctx, cache_dir)
    return run


def _check_and_charge(
    iface: MeshInterface, run: ProbeRun, cache_dir: Path, *, link: _Link
) -> ProbePlan:
    """Plan the probe as the connected gateway is set, and charge it to the journal.

    Returns:
        The plan. Without a refusal it is charged.

    Raises:
        ConnectionFailedError: If the connection is gone, or was made again meanwhile.
    """
    request, inputs = run.request, run.request.inputs
    link.require_same(charged=False)
    live = _read_gateway(iface, request.target)
    findings, no_key = _judge(live, request)
    run.gateway_key = live.target_key
    if not any(finding.code is DmLiveRefusalCode.WRONG_GATEWAY for finding in findings):
        inputs = _with_live_settings(iface, inputs)

    def planned(inputs: DmInputs, *more: Finding) -> ProbePlan:
        plan = plan_probe(inputs, request.kinds, version=request.version, no_key=no_key)
        return dataclasses.replace(plan, refusals=(*plan.refusals, *findings, *more))

    journal_path = cache_dir / JOURNAL_FILENAME
    try:
        make_private_dirs(journal_path.parent)
        with exclusive_lock(journal_path, timeout=_LOCK_SECONDS):
            now, journal = time.time(), read_journal(cache_dir)
            inputs = dataclasses.replace(inputs, journal=journal, now=now)
            plan = planned(inputs)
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
    return planned(inputs, unwritten)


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
    link: _Link,
) -> None:
    """Send the charged requests one after the other, each once its forerunner is over.

    Raises:
        ConnectionFailedError: If the connection was made again before the first request, or
            fails while that is sent.
    """
    gateway = run.request.gateway
    # What is already here was received before the first request.
    for _ in range(MAX_PACKETS):
        if packets.take(timeout=0) is None:
            break
    collector = run.collector = Collector(
        gateway=gateway.node,
        target=run.request.target,
        gateway_has_key=bool(run.gateway_key),
    )
    entry = (iface.nodesByNum or {}).get(int(gateway.node)) or {}
    user = own_user(entry, key=gateway.key)
    run.unsent = {packet.kind: "" for packet in plan.packets}
    lost: ConnectionFailedError | None = None
    for packet in plan.packets:
        payload = request_payload(packet.kind, user=user, entry=entry, now=time.time())
        if collector.other_key:
            run.unsent[packet.kind] = _OTHER_KEY
        elif lost is not None:
            run.unsent[packet.kind] = _LINK_LOST
        elif payload is None:
            run.unsent[packet.kind] = _NO_OWN_RECORD
        else:
            try:
                wait = _send(iface, packet, payload, run, collector, link=link)
            except ConnectionFailedError as exc:
                if not run.sent:
                    raise
                lost = exc
                run.unsent[packet.kind] = _IN_DOUBT if run.is_sending else _LINK_LOST
                continue
            ctx.info(f"Asked for {KIND_NAMES[packet.kind]}. Waiting up to {wait:.0f} s...")
            _wait(packets, collector, packet.kind)
    if lost is not None or link.made_again:
        ctx.warn(
            "The connection to the gateway was made again meanwhile: another program may be "
            "connected to it, or it restarted. An answer may have gone to that program."
        )


def _send(
    iface: MeshInterface,
    packet: ProbePacket,
    payload: bytes,
    run: ProbeRun,
    collector: Collector,
    *,
    link: _Link,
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
        error=_routing_error(message, request_id) if request_id else None,
        is_signed=message.xeddsa_signed,
        hops=came if message.hop_start and 0 <= came <= message.hop_start else None,
        snr=round(message.rx_snr, 2) if is_heard else None,
    )

"""The sending half of ``mesh dm``'s ``--transmit``: one command, once, over a gateway.

**The only module of ``mesh dm`` that puts a packet on the mesh.** In this order:

1. connect to the gateway and compare it with the database
   (:func:`~meshprovision.dm.ask.live_findings`), and plan the command again with the
   gateway's own region, preset and hop limit;
2. write the airtime charge, under the journal's lock. It is never taken back; when it
   cannot be written, nothing is sent;
3. hand the command to the gateway with one ``sendData``, unless the library has made the
   connection again since step 1: whatever answers then was not checked;
4. wait for the reply, store it, disconnect, and print it; with ``--record``, write what it
   states to the database, as ``mesh dm import --record`` does. The database is locked only
   then, not while waiting. When the node says that its reply has more pages than were
   charged, a charge for some more is added to the journal first.

``!seed`` also leaves a note that a transfer is running, and ``!install`` one that the node may
reboot, written with the charge and brought in line with how the command ended
(:mod:`meshprovision.cli.dm_seed_log`, :mod:`meshprovision.cli.dm_install_log`). Whether the
operator confirmed it is asked before this module is reached.

There is no second attempt. The firmware repeats an unacknowledged packet by itself, which
the estimate includes. The library keeps a packet only until it has written it. When the
call is cut off before that (Ctrl-C while it waits for room in the gateway's queue), its next
message on the link, a keepalive or the goodbye, would still send the packet, so the
library's queue is emptied after the call, however that ends.

``publicKey`` is the recorded key of the asked node: the firmware refuses a packet whose key
is not the one it holds, and does not fall back to the channel's encryption when
``pkiEncrypted`` is set (read in ``Router.cpp`` of firmware 2.8.4). ``hopLimit`` is left to
the library, which takes the gateway's own setting. No key is ever logged or printed.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import time
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from meshprovision import enums
from meshprovision.cli.common import echo_json
from meshprovision.cli.dm import _print_parsed, _print_parts, _record_reply, _Recorded
from meshprovision.cli.dm_install_log import InstallLog, install_result, report_install
from meshprovision.cli.dm_listen import received_packet
from meshprovision.cli.dm_next import Asked, next_after_answer
from meshprovision.cli.dm_seed_log import (
    SEED_COMMANDS,
    SeedLog,
    note_finish,
    report_seed,
    seed_result,
)
from meshprovision.cli.signals import terminate_as_interrupt
from meshprovision.cli.transport import TransportOptions, connected_with_progress, resolve_backend
from meshprovision.datasources.json_store import make_private_dirs
from meshprovision.db.locking import exclusive_lock
from meshprovision.dm.airtime import JOURNAL_FILENAME, read_journal, write_journal
from meshprovision.dm.ask import (
    PAGES_EXTRA_SECONDS,
    Answer,
    LiveGateway,
    Outcome,
    Peer,
    live_findings,
)
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import CacheError, ConnectionFailedError, DbError, ExitCode
from meshprovision.provisioning.fromradio_capture import MAX_PACKETS, collect_packets
from meshprovision.remote.dm_plan import (
    AirtimeCharge,
    DmInputs,
    DmPlan,
    extra_pages,
    extra_pages_seconds,
    plan_dm,
    with_charge,
)
from meshprovision.remote.dm_render import dm_plan_to_json, render_dm_text
from meshprovision.remote.plan_types import DmLiveRefusalCode, Finding

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from meshtastic.mesh_interface import MeshInterface
    from meshtastic.protobuf import mesh_pb2

    from meshprovision.cli.common import CliContext
    from meshprovision.dm.store import StoredReply
    from meshprovision.provisioning.fromradio_capture import PacketLog

__all__ = ["AskRequest", "RecordOptions", "not_sent_json", "transmit_command"]

_POLL_SECONDS: Final[float] = 0.5
_LOCK_SECONDS: Final[float] = 5.0
"""How long to wait for another run's journal write, which takes milliseconds."""

_MAX_HOP_LIMIT: Final[int] = 7

_NO_SOCKET: Final[object] = object()
"""Stands for the socket of a transport that has none."""

_NOTHING_RECORDED: Final[_Recorded] = _Recorded()


@dataclass(frozen=True, slots=True)
class AskRequest:
    """A command that no offline rule refuses.

    Attributes:
        inputs: What it was planned from.
        gateway: The gateway and its recorded key.
        target: The node to ask and its recorded key.
    """

    inputs: DmInputs
    gateway: Peer
    target: Peer


@dataclass(frozen=True, slots=True)
class RecordOptions:
    """How to write a reply's facts to the database, with ``--record``.

    Attributes:
        yes: Whether to do it without asking.
        discard_extra_content: Whether to save over content mesh does not keep.
    """

    yes: bool
    discard_extra_content: bool


def not_sent_json(plan: DmPlan) -> dict[str, object]:
    """Return the ``--json`` document of a command that was not sent.

    Args:
        plan: The plan, with what refuses it.
    """
    return _document(plan, sent=False, outcome=Outcome.NOT_SENT)


def _document(
    plan: DmPlan,
    *,
    sent: bool,
    outcome: Outcome,
    answer: Answer | None = None,
    stored: StoredReply | None = None,
    recorded: _Recorded = _NOTHING_RECORDED,
) -> dict[str, object]:
    """Return the plan's document with how the command ended."""
    parts = [] if answer is None else answer.parts
    return {
        **dm_plan_to_json(plan),
        "dry_run": False,
        "sent": sent,
        "outcome": outcome.value,
        "nak": None if answer is None else answer.nak,
        "reply_id": None if stored is None else stored.id,
        "parts": list(parts),
        "missing_pages": (
            None if answer is None or answer.missing_pages is None else [*answer.missing_pages]
        ),
        "parsed": parse_reply(plan.command, parts).to_json_dict() if parts else None,
        **_result(plan.command, parts),
        **recorded.to_json_dict(),
    }


def _result(command: DmCommand, parts: list[str]) -> dict[str, object]:
    """Return what the answer to a command that changes something says, as a key of its own."""
    if command is DmCommand.INSTALL:
        return {"result": install_result(parts)}
    return {"result": seed_result(command, parts)} if command in SEED_COMMANDS else {}


class _Step(StrEnum):
    """How far the run is, as an interrupt reports it."""

    CHECKING = ""
    CHARGING = "was not sent, but may already be charged to the airtime journal."
    CHARGED = "was not sent, but stays charged to the airtime journal."
    SENDING = (
        "may have been sent, and stays charged to the airtime journal. A reply that comes "
        "later is not stored."
    )
    SENT = (
        "was sent, and stays charged to the airtime journal. A reply that comes later is not "
        "stored."
    )


@dataclass(slots=True)
class _Run:
    """What has happened so far, also when an interrupt ends the run.

    Attributes:
        step: How far it is.
        plan: The plan that was charged.
        answer: What came, once the command is sent.
        stored: The reply, once it is stored.
        failure: Why it could not be stored.
        recorded: What ``--record`` wrote of it to the database.
        extra: The charge for pages beyond the ones charged before sending, if any.
        extra_written: Whether that is in the journal; ``None`` while it was not tried.
        note: The note of a transfer or an install, once the command is about to be charged.
    """

    step: _Step = _Step.CHECKING
    plan: DmPlan | None = None
    answer: Answer | None = None
    stored: StoredReply | None = None
    failure: CacheError | None = None
    recorded: _Recorded = _NOTHING_RECORDED
    extra: AirtimeCharge | None = None
    extra_written: bool | None = None
    note: SeedLog | InstallLog | None = None

    def settle_note(self, ctx: CliContext) -> None:
        """Bring the note of a transfer or install in line with how far the command got."""
        if self.note is not None:
            handed_over = self.step in (_Step.SENDING, _Step.SENT)
            self.note.settle(
                ctx, handed_over=handed_over, answer=self.answer, timeout=_LOCK_SECONDS
            )

    def store_reply(
        self, ctx: CliContext, store: ReplyStore, request: AskRequest, cache_dir: Path
    ) -> None:
        """Store what has come of the reply, unless that was done or tried already."""
        if self.answer is None or not self.answer.parts or self.stored or self.failure:
            return
        try:
            self.stored = store.add(request.target.node, request.inputs.command, self.answer.parts)
        except CacheError as exc:
            self.failure = exc
        else:
            note_finish(ctx, cache_dir, self.stored)

    def charge_extra_pages(self, ctx: CliContext, plan: DmPlan, cache_dir: Path) -> None:
        """Charge the pages beyond the ones charged before sending, once; warn when it fails.

        The relays pay for every page the node sends, also for one that did not come here.
        Its word for how many there are is taken only up to a fixed number of pages.
        An interrupt can cut this off after the write, and then it is called again: the
        charge is kept, so that a second one is not added.
        """
        if self.answer is None or self.extra_written is not None:
            return
        if self.extra is None:
            seconds = extra_pages_seconds(plan, self.answer.pages)
            if not seconds:
                return
            self.extra = AirtimeCharge(time.time(), plan.destination, seconds)
        written = _add_charge(cache_dir, self.extra)
        self.extra_written = written
        if not written:
            missing = extra_pages(plan, self.answer.pages)
            ctx.warn(
                f"The airtime journal ({cache_dir / JOURNAL_FILENAME}) cannot be written, so "
                f"{missing} page(s) are missing from it: the relays paid more than it says."
            )


def _add_charge(cache_dir: Path, charge: AirtimeCharge) -> bool:
    """Add a charge to the journal under its lock, unless it is there; say whether it is."""
    try:
        with exclusive_lock(cache_dir / JOURNAL_FILENAME, timeout=_LOCK_SECONDS):
            journal = read_journal(cache_dir)
            if journal is None:
                return False
            return charge in journal or write_journal(cache_dir, with_charge(journal, charge))
    except (OSError, DbError):
        return False


class _Link:
    """The connection the checks are made over, to tell it from one made later.

    The library makes a lost TCP connection again by itself, and ``isConnected`` stays set
    meanwhile. Whatever answers then is not checked. Its socket shows that at once: ``None``
    for the second it waits, then another one. The handshake count shows it for a transport
    without a ``socket``, but only when the device has begun to answer.
    """

    def __init__(self, iface: MeshInterface, packets: PacketLog) -> None:
        """Remember the connection as it is now."""
        self._iface = iface
        self._packets = packets
        self._handshakes = packets.handshakes
        self._socket = self._current_socket()

    def _current_socket(self) -> object:
        return getattr(self._iface, "socket", _NO_SOCKET)

    @property
    def made_again(self) -> bool:
        """Whether a device began another handshake since."""
        return self._packets.handshakes != self._handshakes

    def require_same(self, *, charged: bool) -> None:
        """Refuse to go on over any other connection.

        Args:
            charged: Whether the command is charged already, for the message.

        Raises:
            ConnectionFailedError: If it is gone, being made again, or another one.
        """
        if (
            self._iface.isConnected.is_set()
            and self._socket is not None
            and self._current_socket() is self._socket
            and not self.made_again
        ):
            return
        cost = (
            "but the command stays charged to the airtime journal"
            if charged
            else "and nothing was charged"
        )
        raise ConnectionFailedError(
            "The connection to the gateway was lost or made again before the command was sent; "
            f"nothing was sent, {cost}.",
            hint="Another program may be connected to it, or it restarted.",
        )


@contextmanager
def _told_on_interrupt(
    ctx: CliContext, run: _Run, store: ReplyStore, request: AskRequest, cache_dir: Path
) -> Iterator[None]:
    """On an interrupt, store what had come and say whether the command was sent and charged."""
    try:
        yield
    except KeyboardInterrupt:
        run.store_reply(ctx, store, request, cache_dir)
        if run.plan is not None:
            run.charge_extra_pages(ctx, run.plan, cache_dir)
        run.settle_note(ctx)
        if run.step is not _Step.CHECKING:
            ctx.warn(f"{request.inputs.text} {run.step}")
        if run.failure is not None:
            ctx.warn(f"What had come of the reply is lost: {run.failure}")
        elif run.stored is not None:
            ctx.warn(f"What had come of the reply is stored as {run.stored.id}.")
        raise


def transmit_command(
    ctx: CliContext,
    request: AskRequest,
    options: TransportOptions,
    *,
    json_output: bool,
    record: RecordOptions | None = None,
    asked: Asked | None = None,
) -> None:
    """Send the command through the gateway, and store and print the reply.

    The reply is stored before disconnecting, which can take seconds.

    Args:
        ctx: The shared CLI context.
        request: The command, which no offline rule refuses.
        options: How to reach the gateway.
        json_output: Whether to emit JSON.
        record: Also write what the reply states to the database; ``None`` not to.
        asked: What the hints go by after an answer; ``None`` for none.

    Raises:
        MeshprovisionError: If the database cannot be written; the reply is printed first.
        click.Abort: If the operator declines to record; the reply is printed first.
        ConnectionFailedError: If the gateway cannot be reached, its connection was made
            again after the checks, or the connection fails while the command is sent.
        CacheError: If the reply cannot be stored; it is printed first.
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP; the charge stays.
        SystemExit: With exit code 5 when the command is refused or no reply came.
    """
    cache_dir = ctx.trusted_cache_dir(create=True)
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    backend = resolve_backend(ctx, options)
    run = _Run()
    with (
        collect_packets() as packets,
        terminate_as_interrupt(),
        _told_on_interrupt(ctx, run, store, request, cache_dir),
    ):
        with connected_with_progress(ctx, backend) as iface:
            link = _Link(iface, packets)
            plan, wait = _check_and_charge(iface, request, cache_dir, link=link, run=run)
            if wait is None:
                run.settle_note(ctx)
            else:
                run.plan = plan
                try:
                    _send_and_wait(
                        ctx, iface, packets, request, plan, wait=wait, link=link, run=run
                    )
                finally:
                    run.store_reply(ctx, store, request, cache_dir)
                    run.charge_extra_pages(ctx, plan, cache_dir)
                    run.settle_note(ctx)
        if run.answer is None:
            _report_refusal(ctx, plan, json_output=json_output)
        else:
            _report_answer(
                ctx, request, plan, run.answer, run, json_output=json_output, record=record
            )
            if asked is not None and not json_output:
                written = run.recorded.facts
                next_after_answer(ctx, cache_dir, asked, plan, run.answer, written=written)
    if run.answer is None or run.answer.outcome is not Outcome.REPLY:
        raise SystemExit(int(ExitCode.PROVISIONING))


def _check_and_charge(
    iface: MeshInterface, request: AskRequest, cache_dir: Path, *, link: _Link, run: _Run
) -> tuple[DmPlan, float | None]:
    """Check the command against the connected gateway, and charge it to the journal.

    Returns:
        The plan as the gateway is set, and for how many seconds to wait for the reply:
        ``None`` when the command is refused and nothing was charged.

    Raises:
        ConnectionFailedError: If the connection is gone, or was made again meanwhile.
    """
    link.require_same(charged=False)
    findings = live_findings(
        _read_gateway(iface, request.target), gateway=request.gateway, target=request.target
    )
    inputs = request.inputs
    if not any(finding.code is DmLiveRefusalCode.WRONG_GATEWAY for finding in findings):
        inputs = _with_live_settings(iface, inputs)
    journal_path = cache_dir / JOURNAL_FILENAME
    unwritten = f"the airtime journal ({journal_path})"
    log = InstallLog if request.inputs.command is DmCommand.INSTALL else SeedLog
    note = run.note = log(cache_dir, request.inputs)
    try:
        make_private_dirs(journal_path.parent)
        with exclusive_lock(journal_path, timeout=_LOCK_SECONDS):
            now = time.time()
            journal = read_journal(cache_dir)
            inputs = note.refreshed(dataclasses.replace(inputs, journal=journal, now=now))
            plan = plan_dm(inputs)
            plan = dataclasses.replace(plan, refusals=(*plan.refusals, *findings))
            estimate = plan.estimate
            if plan.refusals or estimate is None or journal is None:
                return plan, None
            charge = AirtimeCharge(now, plan.destination, estimate.ledger.relay_seconds)
            link.require_same(charged=False)
            if not note.begin(now):
                unwritten = note.what
            elif _write_charge(cache_dir, with_charge(journal, charge), run):
                run.step = _Step.CHARGED
                return plan, estimate.timings[-1].deadline_worst_case
    except (OSError, DbError):
        plan = plan_dm(inputs)
    run.step = _Step.CHECKING
    finding = Finding(
        DmLiveRefusalCode.JOURNAL_NOT_WRITTEN,
        f"{unwritten} cannot be written, and a command that is not "
        "charged is not sent; check that the directory can be written and the disk is not full.",
    )
    return dataclasses.replace(plan, refusals=(*plan.refusals, *findings, finding)), None


def _write_charge(cache_dir: Path, journal: tuple[AirtimeCharge, ...], run: _Run) -> bool:
    """Write the journal with the new charge, noting for an interrupt that it may be there."""
    run.step = _Step.CHARGING
    return write_journal(cache_dir, journal)


def _read_gateway(iface: MeshInterface, target: Peer) -> LiveGateway:
    """Read what the connected node says, from what the handshake brought."""
    known = (iface.nodesByNum or {}).get(int(target.node))
    status = iface.queueStatus
    return LiveGateway(
        number=0 if iface.myInfo is None else iface.myInfo.my_node_num,
        key=bytes(iface.localNode.localConfig.security.public_key),
        knows_target=known is not None,
        target_key=_node_key(known or {}),
        queue_full=status is not None and status.free <= 0,
    )


def _node_key(node: dict[str, Any]) -> bytes:
    """Return the public key of an entry of the library's node list, empty without one."""
    try:
        return base64.b64decode(node.get("user", {}).get("publicKey", ""), validate=True)
    except (binascii.Error, ValueError, TypeError):
        return b""


def _with_live_settings(iface: MeshInterface, inputs: DmInputs) -> DmInputs:
    """Put the gateway's own radio settings in place of the template's."""
    lora = iface.localNode.localConfig.lora
    preset = enums.modem_preset_table().try_name(lora.modem_preset) or str(lora.modem_preset)
    return dataclasses.replace(
        inputs,
        region=enums.region_table().try_name(lora.region) or str(lora.region),
        preset=preset if lora.use_preset else None,
        hop_limit=min(lora.hop_limit, _MAX_HOP_LIMIT),
        override_duty_cycle=lora.override_duty_cycle,
        settings_of="the gateway",
    )


def _send_and_wait(
    ctx: CliContext,
    iface: MeshInterface,
    packets: PacketLog,
    request: AskRequest,
    plan: DmPlan,
    *,
    wait: float,
    link: _Link,
    run: _Run,
) -> None:
    """Send the charged command and collect the reply in ``run.answer``.

    Raises:
        ConnectionFailedError: If the connection was made again since the checks, or fails
            while the command is sent.
    """
    # What is already here was received before the command.
    for _ in range(MAX_PACKETS):
        if packets.take(timeout=0) is None:
            break
    sent_at = time.time()
    packet_id = _send(iface, plan.text, request.target, link=link, run=run)
    answer = run.answer = Answer(
        gateway=request.gateway.node,
        target=request.target,
        sent_at=sent_at,
        deadline=time.monotonic() + wait,
        command=request.inputs.command,
    )
    pages = ""
    if request.inputs.command is DmCommand.DIRECTS:
        pages = f", and up to {PAGES_EXTRA_SECONDS:.0f} s more for its pages"
    ctx.info(
        f"Sent {plan.text} to {plan.destination} through {plan.gateway}. "
        f"Waiting up to {wait:.0f} s for the reply{pages}..."
    )
    while (left := answer.remaining(now=time.monotonic())) > 0:
        message = packets.take(timeout=min(_POLL_SECONDS, left))
        if message is not None:
            _look_at(message, answer, packet_id=packet_id, gateway=request.gateway)
    if link.made_again and not answer.parts:
        ctx.warn(
            "The connection to the gateway was made again meanwhile: another program may be "
            "connected to it, or it restarted. The command may not have reached the gateway, "
            "or the reply may have gone to that program."
        )


def _send(iface: MeshInterface, text: str, target: Peer, *, link: _Link, run: _Run) -> int:
    """Hand the command to the gateway, once.

    Returns:
        The packet's id.

    Raises:
        ConnectionFailedError: If the connection is not the checked one any more: nothing is
            sent then. Also if the library fails. Whether the gateway got the command is
            then unknown, and it is not tried again.
    """
    from meshtastic.protobuf import portnums_pb2

    link.require_same(charged=True)
    run.step = _Step.SENDING
    try:
        packet = iface.sendData(
            text.encode("ascii"),
            destinationId=int(target.node),
            portNum=portnums_pb2.PortNum.TEXT_MESSAGE_APP,
            wantAck=True,
            pkiEncrypted=True,
            publicKey=target.key,
        )
        run.step = _Step.SENT
    except Exception as exc:
        raise ConnectionFailedError(
            f"The connection to the gateway failed while {text} was being sent "
            f"({type(exc).__name__}). It may have been sent, and stays charged to the airtime "
            "journal.",
            hint="It is not sent again. `mesh dm listen` stores a reply that still comes.",
        ) from exc
    finally:
        # A packet the library has not written yet must not go out later.
        iface.queue.clear()
    return int(packet.id)


def _look_at(
    message: mesh_pb2.MeshPacket, answer: Answer, *, packet_id: int, gateway: Peer
) -> None:
    """Give a received packet to the answer: a text, or a routing result for our packet."""
    error = _routing_error(message, packet_id) if message.to == int(gateway.node) else None
    if error is not None:
        answer.add_routing(getattr(message, "from"), error)
    else:
        answer.add(received_packet(message), now=time.monotonic())


def _routing_error(message: mesh_pb2.MeshPacket, packet_id: int) -> str | None:
    """Return the routing error a packet reports for ours, ``None`` when it reports none.

    ``NONE`` is an acknowledgement. A number without a name is returned as its digits.
    """
    from google.protobuf.message import DecodeError
    from meshtastic.protobuf import mesh_pb2, portnums_pb2

    if (
        message.WhichOneof("payload_variant") != "decoded"
        or message.decoded.portnum != portnums_pb2.PortNum.ROUTING_APP
        or message.decoded.request_id != packet_id
    ):
        return None
    routing = mesh_pb2.Routing()
    try:
        routing.ParseFromString(message.decoded.payload)
    except DecodeError:
        return None
    if routing.WhichOneof("variant") != "error_reason":
        return None
    try:
        return str(mesh_pb2.Routing.Error.Name(routing.error_reason))
    except ValueError:
        return str(routing.error_reason)


def _report_refusal(ctx: CliContext, plan: DmPlan, *, json_output: bool) -> None:
    """Print why nothing was sent."""
    if json_output:
        echo_json(not_sent_json(plan))
    else:
        heading = f"{plan.text} to {plan.destination} was not sent, and nothing was charged."
        ctx.print_out(render_dm_text(plan, heading=heading))


def _report_answer(
    ctx: CliContext,
    request: AskRequest,
    plan: DmPlan,
    answer: Answer,
    run: _Run,
    *,
    json_output: bool,
    record: RecordOptions | None,
) -> None:
    """Print how the command ended, and record what the reply states.

    The JSON document says what was recorded, so it comes last, but it comes also when
    recording fails. A reply that could not be stored is not recorded either.

    Raises:
        CacheError: If the reply could not be stored, once it is printed.
    """

    def record_facts() -> None:
        if record is not None and answer.parts and run.failure is None:
            run.recorded = _record_reply(
                ctx.with_assume_yes(record.yes),
                request.target.node,
                parse_reply(plan.command, answer.parts),
                discard_extra_content=record.discard_extra_content,
            )

    def print_document() -> None:
        echo_json(
            _document(
                plan,
                sent=True,
                outcome=answer.outcome,
                answer=answer,
                stored=run.stored,
                recorded=run.recorded,
            )
        )

    if answer.rejected:
        counts = ", ".join(f"{count} {reason}" for reason, count in answer.rejected.items())
        ctx.warn(f"Ignored text(s) from {plan.destination}: {counts}.")
    _warn_of_pages(ctx, plan, answer, run)
    if json_output:
        report_seed(ctx, plan, answer, hinted=False)
        report_install(ctx, plan, answer, hinted=False)
        try:
            record_facts()
        except Exception:
            print_document()
            raise
        print_document()
    else:
        _print_answer(ctx, plan, answer, run.stored)
        hinted = not ctx.settings.no_hints and run.failure is None
        report_seed(ctx, plan, answer, hinted=hinted)
        report_install(ctx, plan, answer, hinted=hinted)
        ctx.require_report_written()
        record_facts()
    if run.failure is not None:
        raise run.failure


def _warn_of_pages(ctx: CliContext, plan: DmPlan, answer: Answer, run: _Run) -> None:
    """Say which pages did not come, and when the node has more than were charged."""
    if answer.missing_pages:
        pages = ", ".join(map(str, answer.missing_pages))
        ctx.warn(f"Page(s) {pages} of the reply did not come. What came is kept.")
    if run.extra is not None:
        charged = len(plan.reply.reply_bytes)
        more, added = answer.pages - charged, extra_pages(plan, answer.pages)
        which = "These" if added == more else f"Only {added} of these"
        done = f" {which} are charged to the airtime journal now." if run.extra_written else ""
        ctx.warn(
            f"{plan.destination} answers in {answer.pages} pages: {more} more than the "
            f"{charged} charged before sending.{done}"
        )


def _print_answer(
    ctx: CliContext, plan: DmPlan, answer: Answer, stored: StoredReply | None
) -> None:
    """Print the outcome and the reply, its text with control characters escaped."""
    node = plan.destination
    if answer.outcome is Outcome.REPLY:
        ctx.success(f"{node} replied to {plan.text} with {len(answer.parts)} message(s):")
        _print_parts(ctx, answer.parts)
        _print_parsed(ctx, parse_reply(plan.command, answer.parts))
        if stored is not None:
            ctx.info(f"Stored as {stored.id}.")
        return
    if answer.nak is not None:
        ctx.warn(f"No reply from {node}: the mesh reports {answer.nak} for {plan.text}.")
    elif answer.acknowledged:
        ctx.warn(
            f"No reply from {node}, though it acknowledged {plan.text}. It answers only a "
            "sender whose key is one of its admin keys."
        )
    else:
        ctx.warn(f"No reply from {node}, and no acknowledgement either.")
    ctx.info("The command stays charged to the airtime journal. mesh does not send it again.")

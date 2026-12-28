"""The sending half of ``mesh dm ask --transmit``: one command, once, over a gateway.

**The only module of ``mesh dm`` that puts a packet on the mesh.** In this order:

1. connect to the gateway and compare it with the database
   (:func:`~meshprovision.dm.ask.live_findings`), and plan the command again with the
   gateway's own region, preset and hop limit;
2. write the airtime charge, under the journal's lock. It is never taken back; when it
   cannot be written, nothing is sent;
3. hand the command to the gateway with one ``sendData``;
4. wait for the reply, then store and print it.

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
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from meshprovision import enums
from meshprovision.cli.common import echo_json
from meshprovision.cli.dm import _print_parsed, _print_parts
from meshprovision.cli.dm_listen import received_packet
from meshprovision.cli.signals import terminate_as_interrupt
from meshprovision.cli.transport import TransportOptions, connected_with_progress, resolve_backend
from meshprovision.datasources.json_store import make_private_dirs
from meshprovision.db.locking import exclusive_lock
from meshprovision.dm.airtime import JOURNAL_FILENAME, read_journal, write_journal
from meshprovision.dm.ask import Answer, LiveGateway, Outcome, Peer, live_findings
from meshprovision.dm.parse import parse_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import CacheError, ConnectionFailedError, DbError, ExitCode
from meshprovision.provisioning.fromradio_capture import MAX_PACKETS, collect_packets
from meshprovision.remote.dm_plan import AirtimeCharge, DmInputs, DmPlan, plan_dm, with_charge
from meshprovision.remote.dm_render import dm_plan_to_json, render_dm_text
from meshprovision.remote.plan_types import DmLiveRefusalCode, Finding

if TYPE_CHECKING:
    from pathlib import Path

    from meshtastic.mesh_interface import MeshInterface
    from meshtastic.protobuf import mesh_pb2

    from meshprovision.cli.common import CliContext
    from meshprovision.dm.store import StoredReply
    from meshprovision.nodeid import NodeId
    from meshprovision.provisioning.fromradio_capture import PacketLog

__all__ = ["AskRequest", "not_sent_json", "transmit_command"]

_POLL_SECONDS: Final[float] = 0.5
_LOCK_SECONDS: Final[float] = 5.0
"""How long to wait for another run's journal write, which takes milliseconds."""

_MAX_HOP_LIMIT: Final[int] = 7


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
        "parsed": parse_reply(plan.command, parts).to_json_dict() if parts else None,
    }


def transmit_command(
    ctx: CliContext, request: AskRequest, options: TransportOptions, *, json_output: bool
) -> None:
    """Send the command through the gateway, and store and print the reply.

    Args:
        ctx: The shared CLI context.
        request: The command, which no offline rule refuses.
        options: How to reach the gateway.
        json_output: Whether to emit JSON.

    Raises:
        ConnectionFailedError: If the gateway cannot be reached, or the connection fails
            while the command is sent.
        CacheError: If the reply cannot be stored; it is printed first.
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP; the charge stays.
        SystemExit: With exit code 5 when the command is refused or no reply came.
    """
    cache_dir = ctx.trusted_cache_dir(create=True)
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    backend = resolve_backend(ctx, options)
    answer = None
    with (
        collect_packets() as packets,
        terminate_as_interrupt(),
        connected_with_progress(ctx, backend) as iface,
    ):
        plan, wait = _check_and_charge(iface, request, cache_dir)
        if wait is not None:
            answer = _send_and_wait(ctx, iface, packets, request, plan, wait=wait, store=store)
    if answer is None:
        _report_refusal(ctx, plan, json_output=json_output)
    else:
        _report_answer(ctx, plan, answer, store, node=request.target.node, json_output=json_output)
    if answer is None or answer.outcome is not Outcome.REPLY:
        raise SystemExit(int(ExitCode.PROVISIONING))


def _check_and_charge(
    iface: MeshInterface, request: AskRequest, cache_dir: Path
) -> tuple[DmPlan, float | None]:
    """Check the command against the connected gateway, and charge it to the journal.

    Returns:
        The plan as the gateway is set, and for how many seconds to wait for the reply:
        ``None`` when the command is refused and nothing was charged.

    Raises:
        ConnectionFailedError: If the connection is already gone.
    """
    if not iface.isConnected.is_set():
        raise ConnectionFailedError("The connection to the gateway was lost; nothing was sent.")
    findings = live_findings(
        _read_gateway(iface, request.target), gateway=request.gateway, target=request.target
    )
    inputs = request.inputs
    if not any(finding.code is DmLiveRefusalCode.WRONG_GATEWAY for finding in findings):
        inputs = _with_live_settings(iface, inputs)
    journal_path = cache_dir / JOURNAL_FILENAME
    try:
        make_private_dirs(journal_path.parent)
        with exclusive_lock(journal_path, timeout=_LOCK_SECONDS):
            now = time.time()
            journal = read_journal(cache_dir)
            plan = plan_dm(dataclasses.replace(inputs, journal=journal, now=now))
            plan = dataclasses.replace(plan, refusals=(*plan.refusals, *findings))
            estimate = plan.estimate
            if plan.refusals or estimate is None or journal is None:
                return plan, None
            charge = AirtimeCharge(now, plan.destination, estimate.ledger.relay_seconds)
            if write_journal(cache_dir, with_charge(journal, charge)):
                return plan, estimate.timings[-1].deadline_worst_case
    except (OSError, DbError):
        plan = plan_dm(inputs)
    unwritten = Finding(
        DmLiveRefusalCode.JOURNAL_NOT_WRITTEN,
        f"the airtime journal ({journal_path}) cannot be written, and a command that is not "
        "charged is not sent; check that the directory can be written and the disk is not full.",
    )
    return dataclasses.replace(plan, refusals=(*plan.refusals, *findings, unwritten)), None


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
    store: ReplyStore,
) -> Answer:
    """Send the charged command and collect the reply.

    Raises:
        ConnectionFailedError: If the connection fails while the command is sent.
        KeyboardInterrupt: When interrupted, after storing what had come and saying whether
            the command was sent.
    """
    answer = None
    try:
        # What is already here was received before the command.
        for _ in range(MAX_PACKETS):
            if packets.take(timeout=0) is None:
                break
        handshakes = packets.handshakes
        sent_at = time.time()
        packet_id = _send(iface, plan.text, request.target)
        answer = Answer(
            gateway=request.gateway.node,
            target=request.target,
            sent_at=sent_at,
            deadline=time.monotonic() + wait,
        )
        ctx.info(
            f"Sent {plan.text} to {plan.destination} through {plan.gateway}. "
            f"Waiting up to {wait:.0f} s for the reply..."
        )
        while (left := answer.remaining(now=time.monotonic())) > 0:
            message = packets.take(timeout=min(_POLL_SECONDS, left))
            if message is not None:
                _look_at(message, answer, packet_id=packet_id, gateway=request.gateway)
    except KeyboardInterrupt:
        done = "may have been sent" if answer is None else "was sent"
        ctx.warn(
            f"{plan.text} {done}, and stays charged to the airtime journal. A reply that "
            "comes later is not stored."
        )
        if answer is not None and answer.parts:
            try:
                stored = store.add(request.target.node, plan.command, answer.parts)
            except CacheError as exc:
                ctx.warn(f"What had come of the reply is lost: {exc}")
            else:
                ctx.warn(f"What had come of the reply is stored as {stored.id}.")
        raise
    if packets.handshakes > handshakes and not answer.parts:
        ctx.warn(
            "The connection to the gateway was made again meanwhile: another program may be "
            "connected to it, or it restarted. The reply may have gone to that program."
        )
    return answer


def _send(iface: MeshInterface, text: str, target: Peer) -> int:
    """Hand the command to the gateway, once.

    Returns:
        The packet's id.

    Raises:
        ConnectionFailedError: If the library fails. Whether the gateway got the command is
            then unknown, and it is not tried again.
    """
    from meshtastic.protobuf import portnums_pb2

    try:
        packet = iface.sendData(
            text.encode("ascii"),
            destinationId=int(target.node),
            portNum=portnums_pb2.PortNum.TEXT_MESSAGE_APP,
            wantAck=True,
            pkiEncrypted=True,
            publicKey=target.key,
        )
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
    plan: DmPlan,
    answer: Answer,
    store: ReplyStore,
    *,
    node: NodeId,
    json_output: bool,
) -> None:
    """Store the reply and print how the command ended.

    Raises:
        CacheError: If the reply cannot be stored, once it is printed.
    """
    stored, failure = None, None
    if answer.parts:
        try:
            stored = store.add(node, plan.command, answer.parts)
        except CacheError as exc:
            failure = exc
    if answer.rejected:
        counts = ", ".join(f"{count} {reason}" for reason, count in answer.rejected.items())
        ctx.warn(f"Ignored text(s) from {plan.destination}: {counts}.")
    if json_output:
        echo_json(_document(plan, sent=True, outcome=answer.outcome, answer=answer, stored=stored))
    else:
        _print_answer(ctx, plan, answer, stored)
        ctx.require_report_written()
    if failure is not None:
        raise failure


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

"""``mesh dm listen`` -- receive replies through a gateway, and send nothing.

It connects to a device, so it is apart from :mod:`meshprovision.cli.dm`,
which promises to name no transport.

**It sends no mesh packet.** The meshtastic library puts one on the mesh only
through ``MeshInterface._sendPacket``. Neither this module nor what the
library does to connect, receive and close leads there: to the gateway go
the request for its configuration, a keepalive every 300 s and the goodbye,
all for the link alone. Checked in ``tests/unit/test_library_send_paths.py``,
``tests/unit/test_receive_only_dm_listen.py`` and, with every sending method
raising, ``tests/e2e/test_e2e_dm_listen.py``.

What a reply to ``!ver`` states about the firmware updates the node's database row
(:mod:`meshprovision.cli.dm_record`). The database is locked for that one save, not while
listening, and a database that cannot be written ends nothing: the reply is stored. Since that
save can wait for another run of mesh, every reply at hand is stored before one is recorded.

The packets come from :func:`~meshprovision.provisioning.fromradio_capture.
collect_packets`, not the library's pubsub. The text of an ignored packet is
neither logged nor printed.
"""

from __future__ import annotations

import logging
import re
import time
from collections import Counter
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    handle_cli_errors,
    node_id_callback,
    pass_cli,
)
from meshprovision.cli.dm_next import next_after_listen
from meshprovision.cli.dm_record import (
    RecordMode,
    record_mode,
    record_option,
    record_reply,
    say_interrupted,
)
from meshprovision.cli.dm_seed_log import note_finish
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.known_nodes import print_missing_nodes
from meshprovision.cli.signals import terminate_as_interrupt
from meshprovision.cli.transport import (
    TransportOptions,
    connected_with_progress,
    resolve_backend,
    transport_options,
)
from meshprovision.dm.listen import IgnoreReason, ReceivedPacket, ReplyCollector, ignore_reason
from meshprovision.dm.parse import parse_reply
from meshprovision.dm.seed_lines import seed_results
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import CacheError, ConnectionFailedError, DetectionError
from meshprovision.nodeid import NodeId
from meshprovision.provisioning.connection import Transport
from meshprovision.provisioning.fromradio_capture import (
    MAX_PACKETS,
    PacketLog,
    collect_packets,
)

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from meshtastic.mesh_interface import MeshInterface
    from meshtastic.protobuf import mesh_pb2

    from meshprovision.cli.common import CliContext
    from meshprovision.dm.store import StoredReply

__all__ = ["dm_listen", "received_packet"]

_logger = logging.getLogger(__name__)

MAX_SECONDS: Final[int] = 3600
"""The longest ``--for``."""

LOST_AFTER_SECONDS: Final[float] = 60.0
"""How long the link may be down before the run fails.

The library reads the configuration again when the gateway restarts, and the
link counts as down until it has."""

_POLL_SECONDS: Final[float] = 0.5
_DURATION_RE: Final[re.Pattern[str]] = re.compile(r"([0-9]{1,5})([smh])")
_UNIT_SECONDS: Final[dict[str, int]] = {"s": 1, "m": 60, "h": 3600}


def _seconds_callback(_ctx: click.Context, param: click.Parameter, value: str) -> int:
    """Turn ``90s``, ``10m`` or ``1h`` into seconds.

    Raises:
        click.BadParameter: If it is no such duration, none, or more than
            :data:`MAX_SECONDS`.
    """
    match = _DURATION_RE.fullmatch(value)
    seconds = 0 if match is None else int(match[1]) * _UNIT_SECONDS[match[2]]
    if not 0 < seconds <= MAX_SECONDS:
        raise click.BadParameter(
            f"{value!r} is not a duration from 1s to 1h, such as 90s or 10m.", param=param
        )
    return seconds


class _Listener:
    """One run: what is stored, what is still coming in, what was ignored."""

    def __init__(
        self,
        ctx: CliContext,
        *,
        packets: PacketLog,
        cache_dir: Path,
        gateway: NodeId,
        known: Mapping[int, NodeId],
        keys: Mapping[int, bytes],
        since: float,
        record: RecordMode,
    ) -> None:
        """Start with nothing received.

        Args:
            ctx: The shared CLI context.
            packets: The packets as they are received.
            cache_dir: The cache directory, where replies go.
            gateway: The node connected to.
            known: The nodes in the database, by number.
            keys: The public keys recorded for them, by number.
            since: When listening began, in epoch seconds.
            record: Whether replies update the database.
        """
        self._ctx = ctx
        self._packets = packets
        self._cache_dir = cache_dir
        self._store = ReplyStore(cache_dir / REPLIES_DIRNAME)
        self._gateway = gateway
        self._known = known
        self._keys = keys
        self._since = since
        self._record = record
        self._collector = ReplyCollector()
        self._ignored: Counter[IgnoreReason] = Counter()
        self._stored: list[StoredReply] = []
        self._unrecorded: list[StoredReply] = []
        self._is_recording_stopped = False
        self._missed = 0
        self._handshakes: int | None = None

    def run(self, iface: MeshInterface, seconds: float) -> None:
        """Receive until the time is up.

        Args:
            iface: The connected interface; only whether it is connected is read.
            seconds: For how long.

        Raises:
            ConnectionFailedError: If the link stays down.
            CacheError: If a reply cannot be stored.
        """
        self._handshakes = self._packets.handshakes
        up = time.monotonic()
        end = up + seconds
        while (now := time.monotonic()) < end:
            if iface.isConnected.is_set():
                up = now
            elif now - up >= LOST_AFTER_SECONDS:
                raise ConnectionFailedError(
                    "The connection to the gateway was lost.",
                    hint="Its service may have stopped, or another program connected to it.",
                )
            self._take(timeout=min(_POLL_SECONDS, end - now))
            try:
                self._save_due()
            except CacheError:
                self._record_stored()
                raise
            self._record_stored()

    def finish(self) -> None:
        """Store what is still open, print the summary, then update the database.

        Raises:
            CacheError: If a reply cannot be stored; those before it are recorded.
            KeyboardInterrupt: If interrupted meanwhile; what is left is named.
        """
        try:
            self.store_rest()
            self._summarize()
        finally:
            self._record_stored()

    def store_rest(self) -> None:
        """Store what is still open, also after an interrupt of this or :meth:`run`.

        Looks at no more than :data:`~meshprovision.provisioning.
        fromradio_capture.MAX_PACKETS` waiting packets, so a sender that never
        stops cannot hold up the end.

        Raises:
            CacheError: If a reply cannot be stored.
        """
        for _ in range(MAX_PACKETS):
            if not self._take(timeout=0):
                break
            self._save_due()
        else:
            self._missed = self._packets.waiting
        for node in self._collector.waiting():
            self._save(node)

    def _summarize(self) -> None:
        """Say what was stored, and what may be missing."""
        total = self._ignored.total()
        counts = ", ".join(
            f"{self._ignored[reason]} {reason}" for reason in IgnoreReason if self._ignored[reason]
        )
        ignored = f"Ignored {total} packet(s): {counts}." if total else "Ignored no packet."
        self._ctx.info(f"Stored {len(self._stored)} reply(s). {ignored}")
        again = 0 if self._handshakes is None else self._packets.handshakes - self._handshakes
        if again:
            self._ctx.warn(
                f"The connection to the gateway was made again {again} time(s): another program "
                "may be connected to it, or it restarted. Replies may have gone to that program, "
                "so replies may be missing here."
            )
        missed = self._missed + self._packets.dropped
        if missed:
            self._ctx.warn(
                f"{missed} packet(s) came faster than they could be read and "
                "were not looked at; a reply may be among them."
            )

    def say_next(self) -> None:
        """Say what to do with what was stored, or why nothing may have come."""
        next_after_listen(
            self._ctx,
            self._cache_dir,
            self._stored,
            gateway=self._gateway,
            ignored=self._ignored.total(),
        )

    def _take(self, *, timeout: float) -> bool:
        """Look at the next packet; ``False`` when none came."""
        message = self._packets.take(timeout=timeout)
        if message is None:
            return False
        packet = received_packet(message)
        reason = ignore_reason(
            packet,
            gateway=self._gateway,
            known=self._known,
            keys=self._keys,
            since=self._since,
        )
        if reason is None and packet.text is not None:
            self._collector.add(self._known[packet.sender], packet.text, now=time.monotonic())
        elif reason is not None:
            self._ignored[reason] += 1
            age = ""
            if reason is IgnoreReason.TOO_OLD:
                age = f" ({int(self._since) - packet.rx_time}s before, by the gateway's clock)"
            _logger.info("ignored a packet from !%08x: %s%s", packet.sender, reason, age)
        return True

    def _save_due(self) -> None:
        """Store every reply that is complete."""
        for node in self._collector.due(now=time.monotonic()):
            self._save(node)

    def _save(self, node: NodeId) -> None:
        """Store a node's reply, then forget it: an interrupt in between loses none."""
        parts = self._collector.parts(node)
        stored = self._store.add(node, None, parts)
        self._collector.close(node)
        self._stored.append(stored)
        self._unrecorded.append(stored)
        note_finish(self._ctx, self._cache_dir, stored)
        parser = parse_reply(None, parts).parser or "format not known"
        self._ctx.success(
            f"{node.display}: {parser}, {len(parts)} message(s), "
            f"{datetime.now(tz=UTC):%H:%M:%S} UTC, stored as {stored.id}"
        )
        for result in seed_results(parts):
            self._ctx.info(
                f"  Its transfer to {result.target} ended: {result.state}, "
                f"{result.done} of {result.total} parts confirmed."
            )

    def _record_stored(self) -> None:
        """Write to the database what the replies stored since the last call state.

        After an interrupt the rest is only named: nobody who stopped it waits again.

        Raises:
            KeyboardInterrupt: If interrupted, once everything left is named.
        """
        while self._unrecorded:
            stored = self._unrecorded.pop(0)
            if self._is_recording_stopped:
                say_interrupted(self._ctx, stored, self._record)
                continue
            key = self._keys.get(int(stored.node), b"")
            try:
                record_reply(self._ctx, self._cache_dir, stored, self._record, sender_key=key)
            except KeyboardInterrupt:  # record_reply named its own reply
                self._is_recording_stopped = True
                self._record_stored()
                raise


def received_packet(message: mesh_pb2.MeshPacket) -> ReceivedPacket:
    """Reduce a packet to what decides about it, its text included only if it is one.

    Args:
        message: The packet as the gateway handed it over.
    """
    from meshtastic.protobuf import portnums_pb2

    text = None
    if (
        message.WhichOneof("payload_variant") == "decoded"
        and message.decoded.portnum == portnums_pb2.PortNum.TEXT_MESSAGE_APP
    ):
        # As mesh dm import does: bytes that are no UTF-8 stay, as lone surrogates.
        text = message.decoded.payload.decode("utf-8", "surrogateescape")
    fields = {descriptor.name: value for descriptor, value in message.ListFields()}
    return ReceivedPacket(
        sender=fields.get("from", 0),  # "from" is a keyword, so it is no attribute
        to=message.to,
        rx_time=message.rx_time,
        pki_encrypted=message.pki_encrypted,
        text=text,
        public_key=message.public_key,
        packet_id=message.id,
    )


def _require_gateway(iface: MeshInterface, gateway: NodeId) -> None:
    """Refuse a device that is not the gateway named.

    Raises:
        DetectionError: If it is another node, or does not say which it is.
    """
    number = 0 if iface.myInfo is None else iface.myInfo.my_node_num
    if number != int(gateway):
        raise DetectionError(
            f"The connected device is !{number:08x}, not the gateway {gateway.display}.",
            hint="Check --host (or --port, --ble-address) and --gateway.",
        )


@click.command(
    name="listen",
    cls=MeshCommand,
    epilog=examples(
        "mesh dm listen --gateway deadbe0a --host 192.0.2.10",
    ),
    context_settings=CONTEXT_SETTINGS,
)
@click.option(
    "--gateway",
    callback=node_id_callback,
    required=True,
    metavar="NODE",
    help="The node to connect to, which the replies are sent to. Another one is refused.",
)
@click.option(
    "--for",
    "seconds",
    callback=_seconds_callback,
    default="10m",
    show_default=True,
    metavar="TIME",
    help="How long to listen, such as 90s, 10m or 1h (the most).",
)
@record_option
@transport_options
@pass_cli
@handle_cli_errors
def dm_listen(
    ctx: CliContext,
    *,
    gateway: NodeId,
    seconds: int,
    record: bool | None,
    port: str | None,
    ble_address: str | None,
    ble_scan: bool,
    host: str | None,
    interface: str | None,
    timeout: int,
    ble_scan_timeout: float,
) -> None:
    """Receive replies sent to a gateway, and store them; sends nothing.

    Connects to the gateway, normally with --host, and stores each private
    message that a node in the database sends to it from then on, for mesh dm
    show; also the result a node sends by itself when a transfer started with
    mesh dm seed has ended. Messages of one node less than 20 s apart are
    stored as one reply. Every other packet is counted and left alone;
    mesh -v dm listen names the reason for each. What a ver reply states about
    the firmware, or an ota reply about an installed image, updates the node's
    database row, unless --no-record is given.

    What the gateway hands to mesh it does not hand to the phone app as well,
    and connecting over TCP may disconnect another program from it.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        gateway: The node to connect to, from ``--gateway``.
        seconds: How long to listen, from ``--for``.
        record: Whether to write what a reply states to the database, from
            ``--record``/``--no-record``; ``None`` to go by the setting.
        port: Serial port, from ``--port``.
        ble_address: BLE address, from ``--ble-address``.
        ble_scan: Whether to scan for BLE devices, from ``--ble-scan``.
        host: TCP host, from ``--host``.
        interface: The transport to force, from ``--interface``.
        timeout: Connect timeout in seconds, from ``--timeout``.
        ble_scan_timeout: BLE scan duration, from ``--ble-scan-timeout``.

    Raises:
        ConnectionFailedError: If the gateway cannot be reached, or the
            connection is lost (exit code 5).
        DetectionError: If another node answers (exit code 5).
        CacheError: If a reply cannot be stored (exit code 3).
        KeyboardInterrupt: On Ctrl-C, SIGTERM or SIGHUP, after storing what
            was received (exit code 130).
    """
    with ctx.open_database() as db:
        records = db.nodes.all()
        known = {int(record.node): record.node for record in records}
        public_keys = db.keys.public_key_map()
        keys = {
            int(record.node): public_keys[record.public_key_ref]
            for record in records
            if record.public_key_ref in public_keys
        }
    print_missing_nodes(ctx, (gateway,), records)
    cache_dir = ctx.trusted_cache_dir(create=True)
    backend = resolve_backend(
        ctx,
        TransportOptions(
            interface=Transport(interface) if interface is not None else None,
            port=port,
            ble_address=ble_address,
            ble_scan=ble_scan,
            host=host,
            timeout=timeout,
            ble_scan_timeout=ble_scan_timeout,
        ),
    )
    with collect_packets() as packets, terminate_as_interrupt():
        listener = _Listener(
            ctx,
            packets=packets,
            cache_dir=cache_dir,
            gateway=gateway,
            known=known,
            keys=keys,
            since=time.time(),
            record=record_mode(ctx, record),
        )
        with connected_with_progress(ctx, backend) as iface:
            _require_gateway(iface, gateway)
            ctx.info(f"Listening on {gateway.display} for {seconds} s; nothing is sent.")
            try:
                listener.run(iface, seconds)
                listener.store_rest()
            except (KeyboardInterrupt, ConnectionFailedError):
                listener.finish()
                raise
            listener.finish()
    ctx.require_report_written()
    listener.say_next()

"""The connected gateway, as the two modules that send see it.

Shared by :mod:`meshprovision.cli.dm_transmit` and :mod:`meshprovision.cli.probe_transmit`: which
connection the checks were made over, what the handshake says of the gateway and the asked node,
the radio settings a plan goes by, and what a routing packet reports. It opens no connection,
and nothing here sends (``tests/unit/test_readonly_dm_boundary.py``). No key is logged or printed.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
from typing import TYPE_CHECKING, Any, Final

from meshprovision import enums
from meshprovision.dm.ask import LiveGateway, Peer
from meshprovision.errors import ConnectionFailedError

if TYPE_CHECKING:
    from meshtastic.mesh_interface import MeshInterface
    from meshtastic.protobuf import mesh_pb2

    from meshprovision.provisioning.fromradio_capture import PacketLog
    from meshprovision.remote.dm_plan import DmInputs

__all__ = ["Link", "read_gateway", "routing_error", "with_live_settings"]

_MAX_HOP_LIMIT: Final[int] = 7

_NO_SOCKET: Final[object] = object()
"""Stands for the socket of a transport that has none."""


class Link:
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

    @property
    def is_same(self) -> bool:
        """Whether it is still the connection the checks were made over."""
        return (
            self._iface.isConnected.is_set()
            and self._socket is not None
            and self._current_socket() is self._socket
            and not self.made_again
        )

    def require_same(self, *, charged: bool) -> None:
        """Refuse to go on over any other connection.

        Args:
            charged: Whether the command is charged already, for the message.

        Raises:
            ConnectionFailedError: If it is gone, being made again, or another one.
        """
        if self.is_same:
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


def read_gateway(iface: MeshInterface, target: Peer) -> LiveGateway:
    """Read what the connected node says, from what the handshake brought."""
    known = (iface.nodesByNum or {}).get(int(target.node))
    status = iface.queueStatus
    return LiveGateway(
        number=0 if iface.myInfo is None else iface.myInfo.my_node_num,
        key=bytes(iface.localNode.localConfig.security.public_key),
        knows_target=known is not None,
        target_key=_node_key(known or {}),
        queue_full=status is not None and status.free <= 0,
        target_heard_at=_heard_at(known or {}),
    )


def _heard_at(node: dict[str, Any]) -> int | None:
    """Return when an entry was last heard by radio; over the internet says nothing of range."""
    at, last = node.get("lastHeard"), node.get("lastReceived")
    is_time = isinstance(at, int) and not isinstance(at, bool) and at > 0
    # The library puts the time of any packet there, and says how it came only in the packet.
    is_online = node.get("viaMqtt") or (isinstance(last, dict) and last.get("viaMqtt"))
    return at if is_time and not is_online else None


def _node_key(node: dict[str, Any]) -> bytes:
    """Return the public key of an entry of the library's node list, empty without one."""
    try:
        return base64.b64decode(node.get("user", {}).get("publicKey", ""), validate=True)
    except (binascii.Error, ValueError, TypeError):
        return b""


def with_live_settings(iface: MeshInterface, inputs: DmInputs) -> DmInputs:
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


def routing_error(message: mesh_pb2.MeshPacket, packet_id: int) -> str | None:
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

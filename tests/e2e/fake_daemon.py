"""A meshtasticd stand-in for the real ``TCPInterface``, at the far end of a socket pair.

The library's own connect, handshake, receive and close code runs; only
``socket.create_connection`` is replaced, so nothing can reach a network. Every message
the client sends is recorded.
"""

from __future__ import annotations

import contextlib
import itertools
import socket
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import pytest
from meshtastic.protobuf import channel_pb2, mesh_pb2, portnums_pb2

__all__ = ["FakeDaemon", "text_packet"]

_START = b"\x94\xc3"
_packet_ids = itertools.count(1)


def text_packet(
    text: str | bytes,
    *,
    sender: int = 0xDEADBE01,
    to: int = 0xDEADBE0A,
    pki: bool = True,
    port: int = portnums_pb2.PortNum.TEXT_MESSAGE_APP,
    age: int | None = 0,
    packet_id: int | None = None,
    key: bytes = b"",
) -> mesh_pb2.MeshPacket:
    """Build a received packet, by default a private text to the gateway.

    Args:
        text: Its payload.
        sender: The node it is from.
        to: The node it is to.
        pki: Whether it came PKI-encrypted.
        port: Its port number.
        age: How many seconds ago it was received; ``None`` for no receive time.
        packet_id: Its id; by default one no other packet has.
        key: The key it was encrypted with, as the gateway says.
    """
    packet = mesh_pb2.MeshPacket(to=to, pki_encrypted=pki, public_key=key)
    packet.id = next(_packet_ids) if packet_id is None else packet_id
    setattr(packet, "from", sender)
    packet.decoded.portnum = port  # type: ignore[assignment]
    packet.decoded.payload = text.encode() if isinstance(text, str) else text
    if age is not None:
        packet.rx_time = int(time.time()) - age
    return packet


@dataclass
class FakeDaemon:
    """The daemon, as node ``node_num``.

    Attributes:
        node_num: The number of the node it runs.
        packets: Builds what it delivers once a client has its configuration.
        settings: Builds what it reports of itself and other nodes in the handshake.
        answers: Builds what it delivers for each mesh packet the client hands over.
        afterwards: Called next, on the daemon's thread, with the connection.
        connections: How many connections it accepts; the next one is refused.
        received: Every message from the client, in order.
    """

    node_num: int = 0xDEADBE0A
    packets: Callable[[], Sequence[mesh_pb2.MeshPacket]] = tuple
    settings: Callable[[], Sequence[mesh_pb2.FromRadio]] = tuple
    answers: Callable[[mesh_pb2.MeshPacket], Sequence[mesh_pb2.FromRadio]] | None = None
    afterwards: Callable[[socket.socket], object] | None = None
    connections: int = 1
    received: list[mesh_pb2.ToRadio] = field(default_factory=list)
    _threads: list[threading.Thread] = field(default_factory=list)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> FakeDaemon:
        """Answer every TCP connection from now on."""
        monkeypatch.setattr(socket, "create_connection", self._accept)
        return self

    def sent(self) -> list[str]:
        """Return the kinds of message the client sent, once it is gone."""
        for thread in self._threads:
            thread.join(timeout=5)
            assert not thread.is_alive()
        return [str(message.WhichOneof("payload_variant")) for message in self.received]

    def _accept(self, *_: object, **__: object) -> socket.socket:
        if len(self._threads) >= self.connections:
            raise ConnectionRefusedError("refused")
        client, server = socket.socketpair()
        thread = threading.Thread(target=self._serve, args=(server,), daemon=True)
        self._threads.append(thread)
        thread.start()
        return client

    def _serve(self, conn: socket.socket) -> None:
        with conn, contextlib.suppress(OSError):
            stream = conn.makefile("rb")
            while byte := stream.read(1):
                if byte != _START[:1] or stream.read(1) != _START[1:]:
                    continue
                message = mesh_pb2.ToRadio()
                message.ParseFromString(stream.read(int.from_bytes(stream.read(2), "big")))
                self.received.append(message)
                if message.HasField("want_config_id"):
                    self._configure(conn, message.want_config_id)
                if message.HasField("packet") and self.answers is not None:
                    _deliver(conn, self.answers(message.packet))

    def _configure(self, conn: socket.socket, nonce: int) -> None:
        own = mesh_pb2.NodeInfo(num=self.node_num)
        own.user.id = f"!{self.node_num:08x}"
        frames = (
            mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=self.node_num)),
            mesh_pb2.FromRadio(node_info=own),
            mesh_pb2.FromRadio(channel=channel_pb2.Channel(role=channel_pb2.Channel.Role.PRIMARY)),
            *self.settings(),
            mesh_pb2.FromRadio(config_complete_id=nonce),
            *(mesh_pb2.FromRadio(packet=packet) for packet in self.packets()),
        )
        _deliver(conn, frames)
        if self.afterwards is not None:
            self.afterwards(conn)


def _deliver(conn: socket.socket, frames: Sequence[mesh_pb2.FromRadio]) -> None:
    for frame in frames:
        data = frame.SerializeToString()
        conn.sendall(_START + len(data).to_bytes(2, "big") + data)

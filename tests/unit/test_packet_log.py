"""``collect_packets``: every received packet, bounded, only while it is open."""

from __future__ import annotations

import pytest
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import mesh_pb2

from meshprovision.provisioning import fromradio_capture
from meshprovision.provisioning.fromradio_capture import PacketLog, collect_packets

pytestmark = pytest.mark.unit


def _packet(number: int) -> mesh_pb2.MeshPacket:
    return mesh_pb2.MeshPacket(id=number, to=1)


def _receive(iface: MeshInterface, number: int) -> None:
    packet = _packet(number)
    setattr(packet, "from", 2)
    iface._handleFromRadio(mesh_pb2.FromRadio(packet=packet).SerializeToString())


def test_packets_are_taken_in_order_and_only_while_the_log_is_open() -> None:
    iface = MeshInterface(noProto=True)

    with collect_packets() as log:
        _receive(iface, 1)
        _receive(iface, 2)
    _receive(iface, 3)

    taken = [log.take(timeout=0) for _ in range(3)]
    assert [packet.id if packet is not None else None for packet in taken] == [1, 2, None]
    assert log.dropped == 0


def test_a_handshake_is_counted_and_a_packet_without_a_sender_kept_from_the_library(
    capsys: pytest.CaptureFixture[str],
) -> None:
    iface = MeshInterface(noProto=True)
    my_info = mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=1))

    with collect_packets() as log:
        iface._handleFromRadio(my_info.SerializeToString())
        iface._handleFromRadio(mesh_pb2.FromRadio(packet=_packet(9)).SerializeToString())

    taken = log.take(timeout=0)
    assert taken is not None
    assert taken.id == 9
    assert log.handshakes == 1
    assert iface.myInfo is not None
    assert capsys.readouterr().out == ""


def test_a_packet_with_a_sender_still_reaches_the_library(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every other command that connects waits for answers that way."""
    handled: list[int] = []
    monkeypatch.setattr(
        MeshInterface, "_handlePacketFromRadio", lambda _self, packet: handled.append(packet.id)
    )

    with collect_packets():
        _receive(MeshInterface(noProto=True), 4)

    assert handled == [4]


def test_a_full_log_counts_what_it_does_not_keep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fromradio_capture, "MAX_PACKETS", 2)
    log = PacketLog()

    for number in range(5):
        log.add(_packet(number))

    assert log.dropped == 3
    first = log.take(timeout=0)
    assert first is not None
    assert first.id == 0

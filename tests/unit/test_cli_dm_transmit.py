"""``cli/dm_transmit.py``'s steps on their own, with a stand-in for the interface."""

from __future__ import annotations

import base64
import collections
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from meshtastic.protobuf import localonly_pb2, mesh_pb2, portnums_pb2

from meshprovision.cli import dm_transmit, gateway_link
from meshprovision.dm.airtime import read_journal, write_journal
from meshprovision.dm.ask import Answer, Peer
from meshprovision.errors import ConnectionFailedError
from meshprovision.nodeid import NodeId
from meshprovision.provisioning.fromradio_capture import PacketLog
from meshprovision.remote.dm_plan import AirtimeCharge
from tests.unit.test_remote_dm_plan import _inputs

pytestmark = pytest.mark.unit

_GATEWAY = Peer(NodeId.from_hex("deadbe0a"), bytes(range(32)))
_TARGET = Peer(NodeId.from_hex("deadbe01"), bytes(range(1, 33)))


def _iface(*, hop_limit: int = 3, connected: bool = True) -> Any:
    config = localonly_pb2.LocalConfig()
    config.security.public_key = _GATEWAY.key
    config.lora.region = config.lora.RegionCode.EU_868
    config.lora.use_preset = True  # LONG_FAST is the preset 0
    config.lora.hop_limit = hop_limit
    is_connected = threading.Event()
    if connected:
        is_connected.set()
    return SimpleNamespace(
        isConnected=is_connected,
        myInfo=SimpleNamespace(my_node_num=int(_GATEWAY.node)),
        localNode=SimpleNamespace(localConfig=config),
        nodesByNum={
            int(_TARGET.node): {"user": {"publicKey": base64.b64encode(_TARGET.key).decode()}}
        },
        queueStatus=None,
        queue=collections.OrderedDict(),
    )


def _link(iface: Any) -> gateway_link.Link:
    return gateway_link.Link(iface, PacketLog())


def _check_and_charge(iface: Any, cache_dir: Path) -> Any:
    return dm_transmit._check_and_charge(
        iface, _request(), cache_dir, link=_link(iface), run=dm_transmit._Run()
    )


def _request() -> dm_transmit.AskRequest:
    return dm_transmit.AskRequest(_inputs(), gateway=_GATEWAY, target=_TARGET)


def test_the_charge_joins_the_others_and_the_wait_is_the_longest_deadline(tmp_path: Path) -> None:
    earlier = AirtimeCharge(time.time() - 600, "!deadbe02", 1.5)
    write_journal(tmp_path, (earlier,))

    plan, wait = _check_and_charge(_iface(), tmp_path)

    assert plan.refusals == ()
    assert wait == pytest.approx(87.6, abs=0.1)  # 4 links at contention window 8
    journal = read_journal(tmp_path)
    assert journal is not None
    assert journal[0] == earlier
    assert journal[1].node == "!deadbe01"
    assert journal[1].relay_seconds == pytest.approx(2.552, abs=0.001)


@pytest.mark.parametrize(("hop_limit", "links"), [(0, 1), (1, 2), (200, 7)])
def test_the_gateways_own_hop_limit_is_used_and_bounded(
    tmp_path: Path, hop_limit: int, links: int
) -> None:
    plan, _ = _check_and_charge(_iface(hop_limit=hop_limit), tmp_path)

    assert plan.estimate is not None
    assert len(plan.estimate.timings) == links


def test_a_connection_already_lost_charges_nothing(tmp_path: Path) -> None:
    with pytest.raises(ConnectionFailedError, match="nothing was sent"):
        _check_and_charge(_iface(connected=False), tmp_path)

    assert read_journal(tmp_path) == ()


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
def test_a_packet_the_library_did_not_write_yet_does_not_go_out_later(
    error: type[BaseException],
) -> None:
    iface = _iface()

    def _cut_off(*_: object, **__: object) -> None:
        iface.queue[7] = "the packet"
        raise error

    iface.sendData = _cut_off

    with pytest.raises((KeyboardInterrupt, ConnectionFailedError)):
        dm_transmit._send(iface, "!ver", _TARGET, link=_link(iface), run=dm_transmit._Run())
    assert not iface.queue


def _routing(payload: bytes, *, to: int = 0xDEADBE0A) -> mesh_pb2.MeshPacket:
    packet = mesh_pb2.MeshPacket(to=to)
    setattr(packet, "from", 0xDEADBE0A)
    packet.decoded.portnum = portnums_pb2.PortNum.ROUTING_APP
    packet.decoded.request_id = 9
    packet.decoded.payload = payload
    return packet


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        (b"\x18\x05", "MAX_RETRANSMIT"),
        (b"\x18\x00", "NONE"),
        (b"\x18\x7f", "127"),  # an error this library has no name for
        (b"\xff", None),
        (b"", None),
    ],
)
def test_a_routing_result_is_read_and_a_damaged_one_ignored(
    payload: bytes, error: str | None
) -> None:
    assert gateway_link.routing_error(_routing(payload), 9) == error


@pytest.mark.parametrize(("to", "nak"), [(0xDEADBE0A, "PKI_FAILED"), (0xDEADBE02, None)])
def test_a_routing_error_counts_only_when_it_is_for_the_gateway(to: int, nak: str | None) -> None:
    payload = mesh_pb2.Routing(error_reason=mesh_pb2.Routing.Error.PKI_FAILED)
    answer = Answer(gateway=_GATEWAY.node, target=_TARGET, sent_at=0.0, deadline=1.0)
    message = _routing(payload.SerializeToString(), to=to)

    dm_transmit._look_at(message, answer, packet_id=9, gateway=_GATEWAY)

    assert answer.nak == nak


def _made_again(iface: Any, _: PacketLog) -> None:
    iface.socket = object()


def _being_made_again(iface: Any, _: PacketLog) -> None:
    iface.socket = None


def _handshake(_: Any, packets: PacketLog) -> None:
    packets.add_handshake()


def _lost(iface: Any, _: PacketLog) -> None:
    iface.isConnected.clear()


@pytest.mark.parametrize("change", [_made_again, _being_made_again, _handshake, _lost])
def test_nothing_is_sent_over_another_connection_than_the_checked_one(change: Any) -> None:
    """The library sets no flag: over TCP it only replaces its socket, a second later."""
    iface, packets = _iface(), PacketLog()
    iface.socket = object()
    sent: list[object] = []
    iface.sendData = lambda *_, **__: sent.append(1)
    link, run = gateway_link.Link(iface, packets), dm_transmit._Run()
    change(iface, packets)

    with pytest.raises(ConnectionFailedError, match="nothing was sent"):
        dm_transmit._send(iface, "!ver", _TARGET, link=link, run=run)
    assert sent == []


def test_a_connection_being_made_again_during_the_checks_is_no_connection(tmp_path: Path) -> None:
    iface = _iface()
    iface.socket = iface.myInfo = None  # not reported as another node

    with pytest.raises(ConnectionFailedError, match="nothing was sent"):
        _check_and_charge(iface, tmp_path)
    assert read_journal(tmp_path) == ()

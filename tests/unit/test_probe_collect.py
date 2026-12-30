"""Which packets answer a probe, what an answer proves, and what became of each request."""

from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from meshtastic.protobuf import mesh_pb2, portnums_pb2, telemetry_pb2

from meshprovision.db.nodes import NodeRecord
from meshprovision.dm.ask import Peer
from meshprovision.dm.listen import ReceivedPacket
from meshprovision.nodeid import NodeId
from meshprovision.probe.collect import (
    Collector,
    Ignored,
    Outcome,
    ProbeReply,
    ProbeResult,
    ReplyPacket,
    Request,
    Trust,
)
from meshprovision.probe.compare import differences
from meshprovision.probe.messages import port_of
from meshprovision.remote.probe_plan import Encryption, ProbeKind

pytestmark = pytest.mark.unit

_GATEWAY, _TARGET, _THIRD = (NodeId.from_hex(h) for h in ("deadbe0a", "deadbe01", "deadbe02"))
_KEY, _OTHER = bytes(range(1, 33)), bytes(range(2, 34))
_IDS = {kind: 100 + index for index, kind in enumerate(ProbeKind)}
_VER: list[str] = json.loads(
    (Path(__file__).parent / "dm_replies" / "ver-1.json").read_text(encoding="utf-8")
)["parts"]

_USER = mesh_pb2.User(long_name="Hilltop", short_name="HILL", hw_model=9, public_key=_KEY)  # type: ignore[arg-type]
_METRICS = telemetry_pb2.Telemetry(device_metrics=telemetry_pb2.DeviceMetrics(battery_level=80))
_PAYLOADS = {
    ProbeKind.NODE_INFO: _USER.SerializeToString(),
    ProbeKind.POSITION: mesh_pb2.Position(
        latitude_i=501234567, longitude_i=201234567, altitude=300
    ).SerializeToString(),
    ProbeKind.TELEMETRY: _METRICS.SerializeToString(),
    ProbeKind.TRACE: mesh_pb2.RouteDiscovery(snr_towards=[20]).SerializeToString(),
}


def _collector(*kinds: ProbeKind, key: bytes = _KEY, gateway_has_key: bool = True) -> Collector:
    collector = Collector(
        gateway=_GATEWAY, target=Peer(_TARGET, key), gateway_has_key=gateway_has_key
    )
    for kind in kinds or tuple(ProbeKind):
        to_node = key and kind in (ProbeKind.TELEMETRY, ProbeKind.VERSION)
        encryption = Encryption.NODE_KEY if to_node else Encryption.CHANNEL
        collector.sent(Request(kind, _IDS[kind], encryption, 1000.0, 10.0, 40.0))
    return collector


def _packet(
    kind: ProbeKind,
    *,
    sender: NodeId = _TARGET,
    to: NodeId = _GATEWAY,
    pki: bool | None = None,
    key: bytes = _KEY,
    text: str | None = None,
    **changes: Any,
) -> ReplyPacket:
    is_encrypted = kind in (ProbeKind.TELEMETRY, ProbeKind.VERSION) if pki is None else pki
    received = ReceivedPacket(
        int(sender), int(to), 1001, is_encrypted, text, key if is_encrypted else b"", 7
    )
    packet = ReplyPacket(
        received, port_of(kind), _PAYLOADS.get(kind, b""), _IDS[kind], None, False, 1, 5.5
    )
    return dataclasses.replace(packet, **changes)


def _error(kind: ProbeKind, error: str, sender: NodeId = _TARGET) -> ReplyPacket:
    port = int(portnums_pb2.PortNum.ROUTING_APP)
    return _packet(kind, sender=sender, pki=False, error=error, port=port, payload=b"")


def _reply(collector: Collector, kind: ProbeKind) -> ProbeReply:
    return next(reply for reply in collector.replies({}) if reply.kind is kind)


@pytest.mark.parametrize("kind", list(_PAYLOADS))
def test_an_answer_to_our_request_ends_the_wait(kind: ProbeKind) -> None:
    collector = _collector(kind)
    assert collector.remaining(kind, now=12.0) == 28.0

    collector.add(_packet(kind), now=12.5)

    reply = _reply(collector, kind)
    assert reply.outcome is Outcome.ANSWERED
    assert (reply.trip_seconds, reply.hops, reply.snr) == (2.5, 1, 5.5)
    assert reply.facts is not None
    assert reply.is_acknowledged
    assert collector.remaining(kind, now=12.5) == 0.0


@pytest.mark.parametrize(
    ("changes", "ignored"),
    [
        ({"sender": _THIRD}, Ignored.OTHER_NODE),
        ({"port": 1}, Ignored.OTHER_PORT),
        ({"payload": b"\xff\xff"}, Ignored.UNREADABLE),
        ({"pki": False}, Ignored.NOT_ENCRYPTED),
        ({"key": b""}, Ignored.KEY_NOT_NAMED),
        ({"to": _THIRD}, None),
        ({"request_id": 0}, None),
        ({"request_id": 999}, None),
    ],
)
def test_what_is_no_answer_leaves_the_wait_open(
    changes: dict[str, Any], ignored: Ignored | None
) -> None:
    collector = _collector(ProbeKind.TELEMETRY)

    collector.add(_packet(ProbeKind.TELEMETRY, **changes), now=12.0)

    assert _reply(collector, ProbeKind.TELEMETRY).outcome is Outcome.NO_ANSWER
    assert collector.ignored_counts() == ({} if ignored is None else {ignored.value: 1})
    assert collector.remaining(ProbeKind.TELEMETRY, now=12.0) == 28.0
    assert collector.other_key == b""


def test_an_answer_is_dated_by_the_clock_of_this_computer() -> None:
    """The request went at 1000 s; the wait is by another clock, on which that was 10 s."""
    collector = _collector(ProbeKind.POSITION)
    collector.add(_packet(ProbeKind.POSITION), now=12.0)
    assert _reply(collector, ProbeKind.POSITION).at == 1002.0


def test_a_repeated_answer_counts_once_and_changes_nothing() -> None:
    collector = _collector(ProbeKind.POSITION)
    collector.add(_packet(ProbeKind.POSITION), now=12.0)
    before = _reply(collector, ProbeKind.POSITION)
    moved = mesh_pb2.Position(latitude_i=1, longitude_i=1).SerializeToString()

    collector.add(_packet(ProbeKind.POSITION, payload=moved), now=13.0)

    assert _reply(collector, ProbeKind.POSITION) == before
    assert collector.ignored_counts() == {"delivered again": 1}


def test_an_answer_that_comes_while_the_next_is_waited_for_still_counts() -> None:
    collector = _collector(ProbeKind.NODE_INFO, ProbeKind.POSITION)
    assert collector.remaining(ProbeKind.NODE_INFO, now=41.0) == 0.0

    collector.add(_packet(ProbeKind.NODE_INFO), now=45.0)

    assert _reply(collector, ProbeKind.NODE_INFO).outcome is Outcome.ANSWERED


@pytest.mark.parametrize(
    ("changes", "trust"),
    [
        ({}, Trust.CHANNEL),
        ({"is_signed": True}, Trust.SIGNED),
        ({"pki": True}, Trust.KEY),
        ({"payload": mesh_pb2.User(long_name="x").SerializeToString()}, Trust.CHANNEL),
    ],
)
def test_what_shows_that_a_node_info_is_its_own(changes: dict[str, Any], trust: Trust) -> None:
    collector = _collector(ProbeKind.NODE_INFO)
    collector.add(_packet(ProbeKind.NODE_INFO, **changes), now=12.0)
    assert _reply(collector, ProbeKind.NODE_INFO).trust is trust


@pytest.mark.parametrize("kind", [ProbeKind.NODE_INFO, ProbeKind.POSITION])
@pytest.mark.parametrize(("held", "trust"), [(True, Trust.SIGNED), (False, Trust.CHANNEL)])
def test_a_signature_counts_only_when_the_gateway_held_the_recorded_key_before(
    kind: ProbeKind, held: bool, trust: Trust
) -> None:
    """Else the gateway checked it against a key that it learned from anybody meanwhile."""
    collector = _collector(kind, gateway_has_key=held)
    collector.add(_packet(kind, is_signed=True), now=12.0)
    assert _reply(collector, kind).trust is trust


@pytest.mark.parametrize("signed", [True, False])
def test_without_a_recorded_key_nothing_is_proven(signed: bool) -> None:
    collector = _collector(ProbeKind.NODE_INFO, ProbeKind.TELEMETRY, key=b"")
    collector.add(_packet(ProbeKind.NODE_INFO, is_signed=signed), now=12.0)
    collector.add(_packet(ProbeKind.TELEMETRY, key=b""), now=12.0)

    assert [reply.trust for reply in collector.replies({})] == [Trust.CHANNEL, Trust.CHANNEL]
    assert collector.other_key == b""


@pytest.mark.parametrize(
    "packet",
    [
        _packet(
            ProbeKind.NODE_INFO,
            payload=mesh_pb2.User(long_name="x", public_key=_OTHER).SerializeToString(),
        ),
        _packet(ProbeKind.TELEMETRY, key=_OTHER),
        _packet(ProbeKind.VERSION, key=_OTHER, text=_VER[0]),
    ],
    ids=["named", "encrypted", "text"],
)
def test_another_key_is_a_conflict_that_ends_everything(packet: ReplyPacket) -> None:
    collector = _collector()

    collector.add(packet, now=12.0)

    assert collector.other_key == _OTHER
    assert all(collector.remaining(kind, now=12.0) == 0.0 for kind in ProbeKind)
    [reply] = [r for r in collector.replies({}) if r.outcome is not Outcome.NO_ANSWER]
    assert reply.outcome is Outcome.OTHER_KEY
    assert (reply.facts, reply.version, reply.trust) == (None, None, None)


def test_an_error_of_the_node_ends_the_wait_and_a_later_answer_replaces_it() -> None:
    collector = _collector(ProbeKind.POSITION)

    collector.add(_error(ProbeKind.POSITION, "NO_RESPONSE"), now=12.0)

    reply = _reply(collector, ProbeKind.POSITION)
    assert (reply.outcome, reply.reason) == (Outcome.REFUSED, "NO_RESPONSE")
    assert reply.is_acknowledged
    assert collector.remaining(ProbeKind.POSITION, now=12.0) == 0.0

    collector.add(_packet(ProbeKind.POSITION), now=13.0)
    assert _reply(collector, ProbeKind.POSITION).outcome is Outcome.ANSWERED
    collector.add(_error(ProbeKind.POSITION, "NO_RESPONSE"), now=14.0)
    assert _reply(collector, ProbeKind.POSITION).outcome is Outcome.ANSWERED


def test_an_error_of_the_gateway_means_it_was_not_sent() -> None:
    collector = _collector(ProbeKind.TELEMETRY)
    collector.add(_error(ProbeKind.TELEMETRY, "RATE_LIMIT_EXCEEDED", _GATEWAY), now=12.0)
    reply = _reply(collector, ProbeKind.TELEMETRY)
    assert (reply.outcome, reply.is_acknowledged) == (Outcome.REFUSED, False)


def test_no_acknowledgement_is_no_refusal_and_the_answer_may_still_come() -> None:
    collector = _collector(ProbeKind.POSITION)
    collector.add(_error(ProbeKind.POSITION, "MAX_RETRANSMIT", _GATEWAY), now=12.0)
    reply = _reply(collector, ProbeKind.POSITION)
    assert (reply.outcome, reply.reason) == (Outcome.NO_ANSWER, "MAX_RETRANSMIT")
    assert collector.remaining(ProbeKind.POSITION, now=12.0) == 28.0


@pytest.mark.parametrize(("sender", "known"), [(_TARGET, True), (_GATEWAY, False)])
def test_only_the_node_itself_confirms_that_it_got_a_request(sender: NodeId, known: bool) -> None:
    """The gateway says ``NONE`` too, when it hears a relay pass the packet on."""
    collector = _collector(ProbeKind.NODE_INFO)
    collector.add(_error(ProbeKind.NODE_INFO, "NONE", sender), now=12.0)
    reply = _reply(collector, ProbeKind.NODE_INFO)
    assert (reply.outcome, reply.is_acknowledged) == (Outcome.NO_ANSWER, known)
    assert collector.remaining(ProbeKind.NODE_INFO, now=12.0) == 28.0


def test_an_error_of_a_third_node_counts_for_nothing() -> None:
    collector = _collector(ProbeKind.NODE_INFO)
    collector.add(_error(ProbeKind.NODE_INFO, "NO_CHANNEL", _THIRD), now=12.0)
    assert _reply(collector, ProbeKind.NODE_INFO) == ProbeReply(
        ProbeKind.NODE_INFO, Outcome.NO_ANSWER
    )


def test_the_answer_to_ver_is_collected_as_mesh_dm_ask_does() -> None:
    collector = _collector(ProbeKind.VERSION)
    collector.add(_packet(ProbeKind.VERSION, text=_VER[0], request_id=0), now=12.0)

    assert 0 < collector.remaining(ProbeKind.VERSION, now=12.0) <= 8.0  # for another part
    reply = _reply(collector, ProbeKind.VERSION)
    assert (reply.outcome, reply.trust, reply.trip_seconds) == (Outcome.ANSWERED, Trust.KEY, 2.0)
    assert reply.texts == (_VER[0],)
    assert reply.version is not None
    assert reply.version.parser == "ver/1"
    assert collector.texts() == [_VER[0]]


@pytest.mark.parametrize(
    ("error", "sender", "outcome"),
    [
        ("PKI_FAILED", _GATEWAY, Outcome.REFUSED),
        ("MAX_RETRANSMIT", _GATEWAY, Outcome.NO_ANSWER),
        ("NONE", _TARGET, Outcome.NO_ANSWER),
    ],
)
def test_ver_can_end_without_an_answer(error: str, sender: NodeId, outcome: Outcome) -> None:
    collector = _collector(ProbeKind.VERSION)
    collector.add(_error(ProbeKind.VERSION, error, sender), now=12.0)
    reply = _reply(collector, ProbeKind.VERSION)
    assert reply.outcome is outcome
    assert reply.is_acknowledged is (error == "NONE")


def test_a_text_without_ver_asked_for_is_left_alone() -> None:
    collector = _collector(ProbeKind.NODE_INFO)
    collector.add(_packet(ProbeKind.VERSION, text="hello", request_id=0), now=12.0)
    assert collector.texts() == []
    assert collector.ignored_counts() == {}


def test_what_was_not_sent_is_listed_in_order_with_the_reason() -> None:
    replies = _collector(ProbeKind.POSITION).replies({ProbeKind.NODE_INFO: "why"})
    assert [(r.kind, r.outcome, r.reason) for r in replies] == [
        (ProbeKind.NODE_INFO, Outcome.NOT_SENT, "why"),
        (ProbeKind.POSITION, Outcome.NO_ANSWER, ""),
    ]


# --- compared with the row ---------------------------------------------------------------


def _row(**cells: Any) -> NodeRecord:
    known = {
        "long_name": "Hilltop",
        "short_name": "HILL",
        "hw_model": "RAK4631",
        "role": "CLIENT",
        "gps_lat": 50.12346,
        "gps_lon": 20.12346,
        "gps_alt": 300,
        "last_updated_ts": datetime(2026, 12, 1, tzinfo=UTC),
    }
    return NodeRecord(node_id="deadbe01", **{**known, **cells})


def _result(*kinds: ProbeKind, **packet: Any) -> ProbeResult:
    collector = _collector(*kinds)
    for kind in kinds:
        collector.add(_packet(kind, **packet), now=12.0)
    return ProbeResult(
        _TARGET, _GATEWAY, collector.replies({}), collector.ignored_counts(), collector.other_key
    )


_ALL = (ProbeKind.NODE_INFO, ProbeKind.POSITION, ProbeKind.TELEMETRY, ProbeKind.TRACE)


def test_a_row_that_agrees_differs_in_nothing() -> None:
    result = _result(*_ALL)
    assert result.has_answer
    assert differences(result, _row()) == ()


def test_each_cell_that_differs_is_named_with_both_values() -> None:
    row = _row(long_name="", role="ROUTER", gps_lat=50.2, gps_alt=None)

    found = [(d.column, d.recorded, d.answered) for d in differences(_result(*_ALL), row)]

    assert found == [
        ("long_name", "", "Hilltop"),
        ("role", "ROUTER", "CLIENT"),
        ("gps_lat", "50.20000", "50.12346"),
        ("gps_lon", "20.12346", "20.12346"),
        ("gps_alt", "", "300"),
    ]


@pytest.mark.parametrize(
    ("bits", "latitude", "differs"),
    [(32, 50.1236, False), (32, 50.1238, True), (16, 50.1260, False), (16, 50.1270, True)],
)
def test_a_position_differs_beyond_its_own_rounding(
    bits: int, latitude: float, differs: bool
) -> None:
    payload = mesh_pb2.Position(
        latitude_i=501234567, longitude_i=201234567, precision_bits=bits
    ).SerializeToString()
    result = _result(ProbeKind.POSITION, payload=payload)
    assert bool(differences(result, _row(gps_lat=latitude))) is differs


@pytest.mark.parametrize(("altitude", "differs"), [(330, False), (331, True), (269, True)])
def test_an_altitude_differs_beyond_the_usual_scatter(altitude: int, differs: bool) -> None:
    found = differences(_result(ProbeKind.POSITION), _row(gps_alt=altitude))
    assert bool(found) is differs


def test_a_key_conflict_compares_nothing() -> None:
    result = dataclasses.replace(_result(ProbeKind.NODE_INFO), other_key=_OTHER)
    assert differences(result, _row(long_name="Old")) == ()


def test_what_ver_states_is_compared() -> None:
    result = _result(ProbeKind.VERSION, text="\n".join(_VER))
    columns = {d.column for d in differences(result, _row(firmware_version="2.6.0"))}
    assert "firmware_version" in columns
    assert columns <= {"firmware_version", "build_env", "bootloader_version"}

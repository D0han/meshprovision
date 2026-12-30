"""What a probe's requests carry, and what is read in the answers, hostile ones included."""

from __future__ import annotations

import base64
from typing import Any

import pytest
from meshtastic.protobuf import mesh_pb2, portnums_pb2, telemetry_pb2

from meshprovision.probe.messages import (
    MAX_NAME,
    MetricFacts,
    PositionFacts,
    RouteFacts,
    UserFacts,
    own_user,
    port_of,
    read_answer,
    request_payload,
)
from meshprovision.remote.probe_plan import ProbeKind

pytestmark = pytest.mark.unit

_KEY = bytes(range(32))
_USER = {
    "id": "!deadbe0a",
    "longName": "Base station",
    "shortName": "BASE",
    "macaddr": "3q2+7woA",
    "hwModel": "RAK4631",
    "role": "ROUTER",
    "publicKey": base64.b64encode(_KEY).decode(),
}
_ENTRY: dict[str, Any] = {"user": _USER, "deviceMetrics": {"batteryLevel": 80, "voltage": 4.0}}
_TARGET, _GATEWAY = 0xDEADBE01, 0xDEADBE0A


def _read(kind: ProbeKind, message: Any) -> Any:
    payload = message if isinstance(message, bytes) else message.SerializeToString()
    return read_answer(kind, payload, target=_TARGET, gateway=_GATEWAY)


def _request(kind: ProbeKind, entry: dict[str, Any]) -> bytes | None:
    return request_payload(kind, user=own_user(entry, key=_KEY), entry=entry, now=1_800_000_000.7)


def test_node_info_carries_the_gateways_whole_record() -> None:
    user = mesh_pb2.User.FromString(_request(ProbeKind.NODE_INFO, _ENTRY) or b"")

    assert (user.id, user.long_name, user.short_name) == ("!deadbe0a", "Base station", "BASE")
    assert user.public_key == _KEY
    assert user.hw_model == mesh_pb2.HardwareModel.RAK4631
    assert user.role == 2
    assert user.macaddr == b""


@pytest.mark.parametrize(
    "change",
    [
        {"longName": ""},
        {"shortName": ""},
        {"id": ""},
        {"publicKey": ""},
        {"publicKey": base64.b64encode(bytes(range(1, 33))).decode()},
        {"hwModel": ["x"]},
        {"publicKey": 7},
    ],
)
def test_node_info_is_not_asked_for_without_the_gateways_whole_record(
    change: dict[str, Any],
) -> None:
    assert _request(ProbeKind.NODE_INFO, {"user": {**_USER, **change}}) is None
    assert _request(ProbeKind.NODE_INFO, {}) is None


def test_a_position_request_carries_the_time_and_no_place() -> None:
    entry = {**_ENTRY, "position": {"latitudeI": 501000000, "longitudeI": 201000000}}
    position = mesh_pb2.Position.FromString(_request(ProbeKind.POSITION, entry) or b"")

    assert [field.name for field, _ in position.ListFields()] == ["time"]
    assert position.time == 1_800_000_000


@pytest.mark.parametrize(
    ("entry", "level"),
    [(_ENTRY, 80), ({}, 0), ({"deviceMetrics": {"batteryLevel": "x"}}, 0)],
)
def test_a_telemetry_request_always_names_device_metrics(entry: dict[str, Any], level: int) -> None:
    telemetry = telemetry_pb2.Telemetry.FromString(_request(ProbeKind.TELEMETRY, entry) or b"")

    assert telemetry.WhichOneof("variant") == "device_metrics"
    assert telemetry.device_metrics.battery_level == level


def test_the_other_two_carry_nothing_and_the_command() -> None:
    assert _request(ProbeKind.TRACE, _ENTRY) == b""
    assert _request(ProbeKind.VERSION, _ENTRY) == b"!ver"


def test_each_kind_has_its_port() -> None:
    ports = portnums_pb2.PortNum
    assert [port_of(kind) for kind in ProbeKind] == [
        ports.NODEINFO_APP,
        ports.POSITION_APP,
        ports.TELEMETRY_APP,
        ports.TRACEROUTE_APP,
        ports.TEXT_MESSAGE_APP,
    ]


def test_a_node_info_is_read() -> None:
    user = mesh_pb2.User(long_name=" Hilltop ", short_name="HILL", hw_model=9, role=2)  # type: ignore[arg-type]
    user.public_key = _KEY

    facts = _read(ProbeKind.NODE_INFO, user)

    assert isinstance(facts, UserFacts)
    assert facts.columns == {
        "long_name": "Hilltop",
        "short_name": "HILL",
        "hw_model": "RAK4631",
        "role": "ROUTER",
    }
    assert facts.public_key == _KEY
    assert "public_key" not in repr(facts)


def test_a_hostile_node_info_is_cut_and_what_makes_no_sense_left_out() -> None:
    user = mesh_pb2.User(long_name="=cmd()\x1b" + "x" * 150, hw_model=60000, role=99)  # type: ignore[arg-type]
    user.public_key = b"short"

    facts = _read(ProbeKind.NODE_INFO, user)

    assert set(facts.columns) == {"long_name"}
    assert len(facts.columns["long_name"]) == MAX_NAME
    assert facts.public_key == b""
    assert _read(ProbeKind.NODE_INFO, mesh_pb2.User(public_key=bytes(32), id="!deadbe01")) is None
    named = mesh_pb2.User(long_name="x", public_key=bytes(32))
    assert _read(ProbeKind.NODE_INFO, named).public_key == b""


def test_a_position_is_read_with_its_precision() -> None:
    position = mesh_pb2.Position(
        latitude_i=501234567, longitude_i=-201234567, altitude=312, time=5, precision_bits=16
    )

    facts = _read(ProbeKind.POSITION, position)

    assert facts == PositionFacts(50.1234567, -20.1234567, 312, 16, 5)
    assert facts.tolerance_degrees == pytest.approx(0.0032768)
    whole = mesh_pb2.Position(latitude_i=1, longitude_i=1)
    assert _read(ProbeKind.POSITION, whole) == PositionFacts(1e-7, 1e-7, None, None, None)


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"time": 5},
        {"latitude_i": 501234567},
        {"latitude_i": 0, "longitude_i": 0},
        {"latitude_i": 910000000, "longitude_i": 1},
        {"latitude_i": 1, "longitude_i": 1810000000},
    ],
)
def test_no_place_is_no_position(fields: dict[str, int]) -> None:
    assert _read(ProbeKind.POSITION, mesh_pb2.Position(**fields)) is None


def test_an_absurd_altitude_is_left_out() -> None:
    facts = _read(
        ProbeKind.POSITION, mesh_pb2.Position(latitude_i=1, longitude_i=1, altitude=2_000_000)
    )
    assert facts.altitude is None


def _metrics(**values: Any) -> Any:
    telemetry = telemetry_pb2.Telemetry()
    telemetry.device_metrics.SetInParent()
    telemetry.device_metrics.MergeFrom(telemetry_pb2.DeviceMetrics(**values))
    return _read(ProbeKind.TELEMETRY, telemetry)


def test_metrics_are_read_and_nonsense_left_out() -> None:
    assert _metrics(
        battery_level=87, voltage=4.05, channel_utilization=3.25, air_util_tx=0.5, uptime_seconds=90
    ) == MetricFacts(87, False, 4.05, 3.25, 0.5, 90)
    assert _metrics(battery_level=101) == MetricFacts(None, True, None, None, None, None)
    assert _metrics(
        battery_level=102, voltage=float("nan"), channel_utilization=float("inf"), air_util_tx=-1.0
    ) == MetricFacts(None, False, None, None, None, None)
    assert _metrics(battery_level=0).battery_percent == 0


def test_another_kind_of_telemetry_is_no_answer() -> None:
    other = telemetry_pb2.Telemetry()
    other.environment_metrics.temperature = 20.0
    assert _read(ProbeKind.TELEMETRY, other) is None


def test_a_route_ends_at_the_node_and_at_the_gateway() -> None:
    route = mesh_pb2.RouteDiscovery(
        route=[0xDEADBE02, 0xFFFFFFFF], snr_towards=[22, -128, -10], snr_back=[8]
    )

    facts = _read(ProbeKind.TRACE, route)

    assert isinstance(facts, RouteFacts)
    assert [(hop.node, hop.snr) for hop in facts.towards] == [
        (0xDEADBE02, 5.5),
        (None, None),
        (_TARGET, -2.5),
    ]
    assert [(hop.node, hop.snr) for hop in facts.back] == [(_GATEWAY, 2.0)]


def test_a_route_without_the_way_back_and_an_endless_one() -> None:
    facts = _read(ProbeKind.TRACE, mesh_pb2.RouteDiscovery(route=list(range(1, 41))))

    assert len(facts.towards) == 9
    assert facts.towards[-1].node == _TARGET
    assert facts.back == ()


@pytest.mark.parametrize("kind", [k for k in ProbeKind if k is not ProbeKind.VERSION])
def test_garbage_is_no_answer(kind: ProbeKind) -> None:
    assert _read(kind, b"\xff\xff\xff") is None
    assert _read(ProbeKind.NODE_INFO, b"\x12\x02\xff\xfe") is None  # a name that is no UTF-8


@pytest.mark.parametrize(
    ("bits", "stated", "metres"), [(0, None, 0), (15, 15, 729), (32, 32, 0), (40, 32, 0)]
)
def test_a_precision_that_is_not_stated_is_not_made_up(
    bits: int, stated: int | None, metres: int
) -> None:
    position = mesh_pb2.Position(latitude_i=1, longitude_i=1, precision_bits=bits)
    facts = _read(ProbeKind.POSITION, position)
    assert (facts.precision_bits, facts.tolerance_metres) == (stated, metres)

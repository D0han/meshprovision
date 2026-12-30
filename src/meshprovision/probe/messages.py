"""The payloads of a probe's requests, and what the payloads of the answers say.

A request is stored by the node that gets it, as whatever the gateway sent about itself, so
each carries only what does no harm there:

- node info: the gateway's own record, whole. Anything less would replace its name on the
  asked node (``NodeInfoModule`` hands a request to ``NodeDB::updateUser``);
- position: the time and nothing else. The firmware keeps the position it has for such a
  message (``NodeDB::updatePosition``), where an empty one would erase it. The gateway's own
  coordinates are not sent;
- telemetry: the gateway's device metrics. Without that part the node does not know which
  telemetry is asked for (``DeviceTelemetryModule::allocReply``), and an empty one would
  replace what it has of the gateway (``NodeDB::updateTelemetry``).

The answers came over the air, from anybody: each value is checked, cut to a sane length or
left out. Names keep odd characters; whoever prints them escapes them.

Pure: no I/O and no clock. The protobuf classes are imported when they are needed, since
loading them takes a while.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Final, TypeAlias

from meshprovision.coordinates import tolerance_degrees, tolerance_metres
from meshprovision.learn.sources import model_name, role_name
from meshprovision.remote.probe_plan import PORT_NAMES, ProbeKind

if TYPE_CHECKING:
    from collections.abc import Sequence

    from google.protobuf.message import Message
    from meshtastic.protobuf import mesh_pb2

__all__ = [
    "MAX_NAME",
    "Facts",
    "MetricFacts",
    "PositionFacts",
    "RouteFacts",
    "RouteHop",
    "UserFacts",
    "own_user",
    "port_of",
    "read_answer",
    "request_payload",
]

MAX_NAME: Final[int] = 64
"""The most characters of a name that are kept; firmware allows fewer."""

_KEY_BYTES: Final[int] = 32
_DEGREES: Final[float] = 1e-7
_FULL_PRECISION: Final[int] = 32
_MAX_ALTITUDE_METRES: Final[int] = 100_000
_POWERED: Final[int] = 101
"""The battery level by which firmware says that a node has external power."""
_MAX_ROUTE: Final[int] = 8
_SNR_UNKNOWN: Final[int] = -128
_SNR_SCALE: Final[int] = 4
_BROADCAST: Final[int] = 0xFFFFFFFF
"""Stands in a route for a node that could not read the packet and so did not add itself."""


@dataclass(frozen=True, slots=True)
class UserFacts:
    """What a node info says.

    Attributes:
        columns: The database columns it states, by name, never blank.
        public_key: The key it names, empty when it names none.
    """

    columns: Mapping[str, str]
    public_key: bytes = field(default=b"", repr=False)


@dataclass(frozen=True, slots=True)
class PositionFacts:
    """What a position says.

    Attributes:
        latitude: Degrees.
        longitude: Degrees.
        altitude: Metres, if stated.
        precision_bits: How many leading bits of the coordinates are real, 32 for all, ``None``
            when it does not say.
        time: When it was so, in Unix seconds, if stated.
    """

    latitude: float
    longitude: float
    altitude: int | None
    precision_bits: int | None
    time: int | None

    @property
    def tolerance_degrees(self) -> float:
        """How far the real coordinates may be off, as the node cut them for privacy."""
        return tolerance_degrees(self._bits)

    @property
    def tolerance_metres(self) -> int:
        """The same in metres of latitude, ``0`` when less than one."""
        return tolerance_metres(self._bits)

    @property
    def _bits(self) -> int:
        return _FULL_PRECISION if self.precision_bits is None else self.precision_bits


@dataclass(frozen=True, slots=True)
class MetricFacts:
    """What device metrics say; ``None`` for what they leave out.

    Attributes:
        battery_percent: The battery level.
        is_powered: Whether the node says that it has external power.
        voltage: Volts.
        channel_utilization: Percent of the time the channel was busy.
        air_util_tx: Percent of the last hour the node transmitted.
        uptime_seconds: Since it started.
    """

    battery_percent: int | None
    is_powered: bool
    voltage: float | None
    channel_utilization: float | None
    air_util_tx: float | None
    uptime_seconds: int | None


@dataclass(frozen=True, slots=True)
class RouteHop:
    """One node on a route.

    Attributes:
        node: Its number, ``None`` for one that could not read the packet.
        snr: How well it heard the packet, in dB, ``None`` when unknown.
    """

    node: int | None
    snr: float | None


@dataclass(frozen=True, slots=True)
class RouteFacts:
    """The way a traceroute took.

    Attributes:
        towards: The relays on the way to the asked node, then that node.
        back: The relays on the way back, then the gateway; empty when the answer does not say.
    """

    towards: tuple[RouteHop, ...]
    back: tuple[RouteHop, ...]


Facts: TypeAlias = UserFacts | PositionFacts | MetricFacts | RouteFacts


def port_of(kind: ProbeKind) -> int:
    """Return the port number a request goes to; its answer comes on the same one.

    Args:
        kind: What is asked for.
    """
    from meshtastic.protobuf import portnums_pb2

    return int(portnums_pb2.PortNum.Value(PORT_NAMES[kind]))


def own_user(entry: Mapping[str, Any], *, key: bytes) -> mesh_pb2.User | None:
    """Return the gateway's own record as it would send it, or ``None`` if that is not whole.

    Args:
        entry: The gateway's entry in the library's node list.
        key: The gateway's public key; a record with another one is somebody else's.
    """
    from google.protobuf import json_format
    from meshtastic.protobuf import mesh_pb2

    user = mesh_pb2.User()
    try:
        json_format.ParseDict(entry.get("user") or {}, user, ignore_unknown_fields=True)
    except (json_format.ParseError, TypeError, ValueError, AttributeError):
        return None
    user.ClearField("macaddr")  # the firmware sends it for old nodes only, and nobody needs it
    is_whole = bool(user.id and user.long_name and user.short_name)
    return user if is_whole and user.public_key == key else None


def request_payload(
    kind: ProbeKind, *, user: mesh_pb2.User | None, entry: Mapping[str, Any], now: float
) -> bytes | None:
    """Build what a request carries.

    Args:
        kind: What is asked for.
        user: From :func:`own_user`.
        entry: The gateway's entry in the library's node list, for its metrics.
        now: The time, in Unix seconds.

    Returns:
        ``None`` for a node info request without the gateway's own whole record: it must not
        be sent.
    """
    from meshtastic.protobuf import mesh_pb2

    if kind is ProbeKind.NODE_INFO:
        return None if user is None else user.SerializeToString()
    if kind is ProbeKind.POSITION:
        return bytes(mesh_pb2.Position(time=int(now)).SerializeToString())
    if kind is ProbeKind.TELEMETRY:
        return _own_metrics(entry, now)
    if kind is ProbeKind.TRACE:
        return bytes(mesh_pb2.RouteDiscovery().SerializeToString())
    return b"!ver"


def _own_metrics(entry: Mapping[str, Any], now: float) -> bytes:
    from google.protobuf import json_format
    from meshtastic.protobuf import telemetry_pb2

    telemetry = telemetry_pb2.Telemetry(time=int(now))
    telemetry.device_metrics.SetInParent()
    try:
        metrics = json_format.ParseDict(
            entry.get("deviceMetrics") or {},
            telemetry_pb2.DeviceMetrics(),
            ignore_unknown_fields=True,
        )
    except (json_format.ParseError, TypeError, ValueError, AttributeError):
        return bytes(telemetry.SerializeToString())
    telemetry.device_metrics.CopyFrom(metrics)
    return bytes(telemetry.SerializeToString())


def read_answer(kind: ProbeKind, payload: bytes, *, target: int, gateway: int) -> Facts | None:
    """Read an answer's payload.

    Args:
        kind: What was asked for; not the version, whose answer is text.
        payload: The payload, as received.
        target: The number of the asked node, where a route ends.
        gateway: The number of the gateway, where the way back ends.

    Returns:
        ``None`` when it cannot be read or says nothing of what was asked.
    """
    from google.protobuf.message import DecodeError
    from meshtastic.protobuf import mesh_pb2, telemetry_pb2

    classes: dict[ProbeKind, type[Message]] = {
        ProbeKind.NODE_INFO: mesh_pb2.User,
        ProbeKind.POSITION: mesh_pb2.Position,
        ProbeKind.TELEMETRY: telemetry_pb2.Telemetry,
        ProbeKind.TRACE: mesh_pb2.RouteDiscovery,
    }
    message: Any = classes[kind]()
    try:
        message.ParseFromString(payload)
    except DecodeError:
        return None
    if kind is ProbeKind.NODE_INFO:
        return _user(message)
    if kind is ProbeKind.POSITION:
        return _position(message)
    if kind is ProbeKind.TELEMETRY:
        return _metrics(message)
    return RouteFacts(
        _hops(message.route, message.snr_towards, target),
        _hops(message.route_back, message.snr_back, gateway) if message.snr_back else (),
    )


def _user(message: Any) -> UserFacts | None:
    values = {
        "short_name": message.short_name.strip()[:MAX_NAME].strip(),
        "long_name": message.long_name.strip()[:MAX_NAME].strip(),
        "hw_model": model_name(str(message.hw_model)),
        "role": role_name(str(message.role)),
    }
    if not values["short_name"] and not values["long_name"]:
        return None
    key = bytes(message.public_key)
    return UserFacts(
        {column: value for column, value in values.items() if value},
        key if len(key) == _KEY_BYTES and any(key) else b"",
    )


def _position(message: Any) -> PositionFacts | None:
    if not (message.HasField("latitude_i") and message.HasField("longitude_i")):
        return None
    latitude, longitude = message.latitude_i * _DEGREES, message.longitude_i * _DEGREES
    is_nowhere = message.latitude_i == 0 and message.longitude_i == 0
    if is_nowhere or abs(latitude) > 90 or abs(longitude) > 180:
        return None
    has_altitude = message.HasField("altitude") and abs(message.altitude) <= _MAX_ALTITUDE_METRES
    bits = message.precision_bits
    return PositionFacts(
        latitude=round(latitude, 7),
        longitude=round(longitude, 7),
        altitude=message.altitude if has_altitude else None,
        precision_bits=min(bits, _FULL_PRECISION) if bits else None,
        time=message.time or None,
    )


def _metrics(message: Any) -> MetricFacts | None:
    if message.WhichOneof("variant") != "device_metrics":
        return None
    metrics = message.device_metrics

    def number(name: str, most: float) -> float | None:
        value = float(getattr(metrics, name))
        is_stated = metrics.HasField(name) and 0 <= value <= most  # false for a NaN too
        return round(value, 3) if is_stated else None

    level = number("battery_level", _POWERED)
    uptime = number("uptime_seconds", 2**32)
    is_powered = level == _POWERED
    return MetricFacts(
        battery_percent=None if level is None or is_powered else int(level),
        is_powered=is_powered,
        voltage=number("voltage", 100) or None,
        channel_utilization=number("channel_utilization", 100),
        air_util_tx=number("air_util_tx", 100),
        uptime_seconds=None if uptime is None else int(uptime),
    )


def _hops(route: Sequence[int], snr: Sequence[int], end: int) -> tuple[RouteHop, ...]:
    """Pair each node with its SNR; the last value is that of the node at the end."""
    nodes = [*route[:_MAX_ROUTE], end]
    heard = [*snr[: len(nodes)], *([_SNR_UNKNOWN] * (len(nodes) - len(snr)))]
    return tuple(
        RouteHop(
            None if node == _BROADCAST else node,
            None if value == _SNR_UNKNOWN else value / _SNR_SCALE,
        )
        for node, value in zip(nodes, heard, strict=True)
    )

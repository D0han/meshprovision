"""The normalized ``NodeObservation`` model and its coercion helpers.

``loranet.py`` and ``lorastats.py`` each map their own source-specific
JSON shape into a single :class:`NodeObservation`, so the merge layer
(``status/merge.py``, a later layer) never has to know which source a
field came from. Every field besides ``node_id``, ``source`` and
``observed_at`` is optional: a source that does not report something
leaves it ``None`` rather than inventing a default.

The module-level coercion helpers (``coerce_*``, ``e7_to_degrees``,
``parse_epoch``, ``parse_iso8601``) exist because both upstream APIs are
loosely typed JSON with observed inconsistencies -- loranet.pl reports
``voltage``/``chUtil`` as *either* ``int`` or ``float``,
and lorastats.pl's ``LastSeen``/``LastBoot`` fields alternate between
offset-aware and naive ISO 8601 strings from the same endpoint within
minutes of each other. Every helper accepts ``object`` and returns
``None`` on anything it cannot confidently coerce, rather than raising --
a malformed field in one node's payload must never fail the whole batch.
"""

from __future__ import annotations

import functools
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Final, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, field_validator

from meshprovision.errors import ConfigError
from meshprovision.nodeid import NodeId
from meshprovision.termsafe import terminal_safe

__all__ = [
    "E7_SCALE",
    "LAST_SEEN_FUTURE_SKEW",
    "LATEST_RENDERABLE_EPOCH",
    "LORASTATS_TIMEZONE",
    "MAX_SEEN_BY_TOPICS",
    "MAX_UPTIME_SECONDS",
    "CoercionTracker",
    "NodeObservation",
    "coerce_float",
    "coerce_int",
    "coerce_str",
    "e7_to_degrees",
    "epoch_seconds",
    "json_number",
    "lorastats_naive_tz",
    "parse_epoch",
    "parse_iso8601",
    "without_future_times",
]

_T = TypeVar("_T")


class CoercionTracker:
    """Counts ``coerce_*`` calls that received a present-but-unparsable value.

    Distinct from :attr:`~meshprovision.datasources.base.DataSource
    .last_fetch_skipped`, which counts a whole *entry* that failed to
    parse at all: this counts one *field* within an otherwise-parsed
    entry whose raw value was present (not ``None``/absent from the
    payload) but a ``coerce_*`` helper still could not confidently
    coerce it -- an upstream schema rename or a shape change would
    otherwise silently zero out that field fleet-wide with no signal
    anywhere. A source's ``fetch_nodes`` resets and aggregates one
    instance per call, the same "how many did the *last* fetch see,
    not a lifetime total" convention ``last_fetch_skipped`` already
    uses.
    """

    def __init__(self) -> None:
        """Initialize with :attr:`failures` at 0."""
        self.failures = 0

    def coerce(self, raw: object, coerce_fn: Callable[[object], _T | None]) -> _T | None:
        """Coerce ``raw`` via ``coerce_fn``, counting a present-but-failed result.

        A blank string given for a text field (:func:`coerce_str`) is a
        value nobody set, such as a node without a name, not a failure.

        Args:
            raw: The raw value read from the payload, before coercion.
            coerce_fn: The ``coerce_*`` helper to apply.

        Returns:
            ``coerce_fn(raw)``.
        """
        result = coerce_fn(raw)
        unset_text = coerce_fn is coerce_str and isinstance(raw, str)
        if raw is not None and result is None and not unset_text:
            self.failures += 1
        return result

    def record_failure(self) -> None:
        """Count one coercion failure directly, for a caller with no single value to coerce.

        For a field whose raw shape itself is wrong (not a single
        malformed value :meth:`coerce` can run a ``coerce_fn`` over --
        for example ``seenBy`` arriving as a list instead of a mapping).
        """
        self.failures += 1


E7_SCALE: Final[float] = 1e7
"""Divisor converting a Meshtastic E7 fixed-point coordinate to degrees."""

LORASTATS_TIMEZONE: Final[str] = "Europe/Warsaw"
"""Timezone assumed for a naive (offset-less) lorastats.pl timestamp.

lorastats.pl's own server is in Poland; :func:`parse_iso8601` attaches
this zone to any timestamp that arrives without a UTC offset, then
normalizes the result to UTC. This is a documented assumption, not a
guarantee -- see :func:`parse_iso8601` for the verified evidence that
the same endpoint returns both naive and offset-aware forms. Loaded only
when needed (see :func:`lorastats_naive_tz`).
"""


@functools.cache
def lorastats_naive_tz() -> ZoneInfo:
    """Load :data:`LORASTATS_TIMEZONE` from the system's time zone data.

    Lazily, so ``--help`` and every command that never reads a lorastats
    time works without it.

    Returns:
        The zone.

    Raises:
        ConfigError: If the system has no time zone data for it.
    """
    try:
        return ZoneInfo(LORASTATS_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(
            f"No time zone data for {LORASTATS_TIMEZONE}, needed to read lorastats.pl times.",
            hint="Install your OS's tzdata package (for example `sudo apt install tzdata`).",
        ) from exc


MAX_SEEN_BY_TOPICS: Final[int] = 32
"""Cap on the number of loranet MQTT gateway topics kept in ``seen_by``."""

MAX_UPTIME_SECONDS: Final[int] = 0xFFFFFFFF
"""Uptime is a 32-bit count of seconds; anything larger is left out."""

LAST_SEEN_FUTURE_SKEW: Final[timedelta] = timedelta(minutes=5)
"""How far ahead of the clock a ``last_seen`` or ``last_device_metrics`` may
be; a later one (a gateway with a wrong clock, a corrupt epoch) is ignored
by :func:`without_future_times`, lorastats' parse_node drops a
``LastSeen``/``LastBoot`` that far after the record was read, and loranet's
drops such a relay, device-metrics or map-report time before choosing
``last_seen``."""


class NodeObservation(BaseModel):
    """One normalized observation of a mesh node from a single data source.

    This is the single shape both ``loranet.py`` and ``lorastats.py`` map
    into, and the only shape ``status/merge.py`` (a later layer) ever
    sees. It is immutable and rejects unknown fields, matching the
    project's immutability convention.

    Attributes:
        node_id: The observed node's canonical id.
        source: Which data source produced this observation -- one of
            :data:`meshprovision.datasources.base.SOURCE_LORANET` or
            :data:`meshprovision.datasources.base.SOURCE_LORASTATS`.
        observed_at: Timezone-aware UTC timestamp of when this
            observation was produced (not necessarily when the node
            itself last reported -- see ``last_seen`` for that).
        region_queried: For lorastats only, which region path segment
            produced this observation. ``None`` for loranet, whose dump
            is not region-scoped.
        short_name: The node's short display name.
        long_name: The node's long display name.
        hw_model: Canonical ``HardwareModel`` enum name when resolvable
            against the installed protobufs, otherwise the raw source
            string (a numeric value newer than the installed protobufs
            degrades to its raw string form rather than being dropped).
        hw_model_value: Numeric ``HardwareModel`` value, when resolvable.
        role: Canonical ``Role`` enum name when resolvable, else the raw
            source string.
        role_value: Numeric ``Role`` value, when resolvable.
        region: Canonical LoRa ``RegionCode`` enum name when resolvable,
            else the raw source string.
        modem_preset: The node's configured modem preset name.
        firmware_version: The node's reported firmware version string.
        latitude: Decimal degrees, or ``None`` when the node has not
            reported (or reported exactly ``0, 0``) a position.
        longitude: Decimal degrees, or ``None``.
        altitude: Altitude in meters, when reported.
        position_precision: Position precision bits, when reported.
        battery_level: Battery level percentage, when reported.
        voltage: Battery voltage, when reported.
        channel_utilization: Channel utilization percentage (loranet
            ``chUtil``), when reported.
        air_util_tx: Air utilization for transmit, percentage (loranet
            ``airUtilTx``), when reported.
        uptime_seconds: Device uptime in seconds, when reported.
        online_local_nodes: Count of other nodes seen locally online, when
            reported.
        neighbor_count: Number of distinct MQTT gateway topics that have
            relayed this node (loranet ``len(seenBy)``), when known.
        seen_by: The (sorted, capped at :data:`MAX_SEEN_BY_TOPICS`) MQTT
            gateway topics that have relayed this node.
        seen_by_times: When each gateway topic in ``seenBy`` last relayed
            this node (loranet; one timestamp per topic, uncapped, in
            ``seenBy`` order; topics whose value is not a valid epoch are
            left out). ``status`` counts them against the current time.
        self_uplink_seen: When the node last uplinked its own packets over
            MQTT (its own gateway topic in ``seenBy``), when known.
        last_seen: Timezone-aware UTC timestamp of the node's most recent
            activity, when known.
        last_boot: Timezone-aware UTC timestamp of the node's most recent
            boot, when known.
        last_device_metrics: Timezone-aware UTC timestamp of the node's
            most recent device-metrics report, when known.
        last_map_report: Timezone-aware UTC timestamp of the node's most
            recent map report, when known.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", arbitrary_types_allowed=True)

    node_id: NodeId
    source: str
    observed_at: datetime
    region_queried: str | None = None

    short_name: str | None = None
    long_name: str | None = None
    hw_model: str | None = None
    hw_model_value: int | None = None
    role: str | None = None
    role_value: int | None = None
    region: str | None = None
    modem_preset: str | None = None
    firmware_version: str | None = None

    latitude: float | None = None
    longitude: float | None = None
    altitude: int | None = None
    position_precision: int | None = None

    battery_level: int | None = None
    voltage: float | None = None
    channel_utilization: float | None = None
    air_util_tx: float | None = None
    uptime_seconds: int | None = None
    online_local_nodes: int | None = None

    neighbor_count: int | None = None
    seen_by: tuple[str, ...] = ()
    seen_by_times: tuple[datetime, ...] = ()
    self_uplink_seen: datetime | None = None
    last_seen: datetime | None = None
    last_boot: datetime | None = None
    last_device_metrics: datetime | None = None
    last_map_report: datetime | None = None

    @field_validator("node_id", mode="before")
    @classmethod
    def _coerce_node_id(cls, value: object) -> NodeId:
        """Coerce ``node_id`` via :meth:`NodeId.parse`.

        Args:
            value: A :class:`NodeId` already, or any value
                :meth:`NodeId.parse` accepts.

        Returns:
            The corresponding :class:`NodeId`.

        Raises:
            meshprovision.errors.NodeIdError: If ``value`` cannot be
                parsed. Propagates directly rather than being wrapped in
                a pydantic ``ValidationError``, since it is already a
                :class:`~meshprovision.errors.MeshprovisionError`
                subclass callers can catch specifically.
        """
        return NodeId.parse(value)  # type: ignore[arg-type]

    @field_validator(
        "observed_at",
        "last_seen",
        "last_boot",
        "last_device_metrics",
        "last_map_report",
        mode="after",
    )
    @classmethod
    def _require_timezone_aware(cls, value: datetime | None) -> datetime | None:
        """Reject a naive datetime on any timestamp field.

        Args:
            value: The already-type-validated datetime, or ``None``.

        Returns:
            ``value`` unchanged.

        Raises:
            ValueError: If ``value`` is a datetime with no ``tzinfo``.
        """
        if value is not None and value.tzinfo is None:
            raise ValueError("datetime fields must be timezone-aware")
        return value


def without_future_times(observation: NodeObservation, *, now: datetime) -> NodeObservation:
    """Drop an observation's ``last_seen`` and ``last_device_metrics`` when in the future.

    A ``last_seen`` more than :data:`LAST_SEEN_FUTURE_SKEW` after ``now``
    would be the newest of every source's for as long as it is reported,
    and keep a node that went silent online. A ``last_device_metrics``
    that far ahead would date the telemetry it comes with as the newest
    reading (an old battery level beating a fresh low one); the telemetry
    is kept, undated.

    Args:
        observation: One source's observation.
        now: The current time. Must be timezone-aware.

    Returns:
        ``observation`` itself, or a copy of it without those times.
    """
    latest = now + LAST_SEEN_FUTURE_SKEW
    future = {
        name: None
        for name, time in (
            ("last_seen", observation.last_seen),
            ("last_device_metrics", observation.last_device_metrics),
        )
        if time is not None and time > latest
    }
    return observation.model_copy(update=future) if future else observation


def e7_to_degrees(value: object, *, limit: float) -> float | None:
    """Convert a Meshtastic E7 fixed-point coordinate to decimal degrees.

    Args:
        value: The raw E7 integer/float value (for example loranet's
            ``latitude``/``longitude`` fields). ``bool`` is rejected even
            though it is technically an ``int`` subtype.
        limit: The maximum valid magnitude of the *converted* degree
            value (``90.0`` for latitude, ``180.0`` for longitude).

    Returns:
        ``value / 1e7``, or ``None`` when ``value`` is not a plain
        ``int``/``float``, or the converted result is outside
        ``[-limit, limit]`` or not finite.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        degrees = value / E7_SCALE
    except OverflowError:  # an int too large for a float
        return None
    if not math.isfinite(degrees):
        return None
    if not (-limit <= degrees <= limit):
        return None
    return degrees


_RENDERABLE_MIN: Final[datetime] = datetime.min.replace(tzinfo=UTC) + timedelta(days=1)
"""Earliest timestamp :func:`parse_epoch`/:func:`parse_iso8601` return.

A UTC offset is always strictly less than a day, so this and
:data:`_RENDERABLE_MAX` bound the instants every local timezone can show:
``mesh status``'s table renders each one with ``value.astimezone()``
(see :func:`meshprovision.status.timefmt.format_local`), which raises
``OverflowError`` for an instant within a day of ``datetime.min``/
``datetime.max`` in a zone that pushes it past the edge. Such a value is
never a real observation -- it is typically a .NET ``DateTime.MinValue``/
``MaxValue`` "never" sentinel -- so it is treated as unparseable.
"""

_RENDERABLE_MAX: Final[datetime] = datetime.max.replace(tzinfo=UTC) - timedelta(days=1)
"""Latest timestamp :func:`parse_epoch`/:func:`parse_iso8601` return; see
:data:`_RENDERABLE_MIN`."""

LATEST_RENDERABLE_EPOCH: Final[float] = _RENDERABLE_MAX.replace(microsecond=0).timestamp()
""":data:`_RENDERABLE_MAX` as whole unix epoch seconds (:func:`parse_epoch`
accepts it): the latest stored epoch time read back (a later one is a corrupt
cache value no timezone can show)."""


def _renderable_or_none(value: datetime) -> datetime | None:
    """Return ``value`` when every local timezone can render it, else ``None``.

    Args:
        value: A timezone-aware datetime.

    Returns:
        ``value`` when it lies within :data:`_RENDERABLE_MIN` ..
        :data:`_RENDERABLE_MAX`; otherwise ``None``.
    """
    if _RENDERABLE_MIN <= value <= _RENDERABLE_MAX:
        return value
    return None


def parse_epoch(value: object) -> datetime | None:
    """Convert a unix epoch seconds value to a timezone-aware UTC datetime.

    Args:
        value: The raw epoch value. ``bool`` is rejected even though it
            is technically an ``int`` subtype; non-positive values are
            rejected (Meshtastic/loranet epoch fields are never
            meaningfully zero or negative).

    Returns:
        The corresponding UTC datetime, or ``None`` when ``value`` is not
        a plain ``int``/``float``, is not positive, is out of range for
        :meth:`datetime.fromtimestamp`, or falls within a day of the
        largest representable datetime (see :data:`_RENDERABLE_MAX`).
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    if value <= 0:
        return None
    try:
        parsed = datetime.fromtimestamp(value, tz=UTC)
    except (OverflowError, OSError, ValueError):
        return None
    return _renderable_or_none(parsed)


def epoch_seconds(value: datetime | None) -> float | None:
    """Return a datetime as unix epoch seconds, the inverse of :func:`parse_epoch`.

    Args:
        value: A timezone-aware datetime, or ``None``.

    Returns:
        ``value.timestamp()``, or ``None`` for ``None``.
    """
    return None if value is None else value.timestamp()


def parse_iso8601(value: object, *, assume_tz: tzinfo | None = None) -> datetime | None:
    """Parse an ISO 8601 string, assuming a timezone when none is given.

    lorastats.pl's ``LastSeen``/``LastBoot`` fields have been verified to
    alternate between naive and offset-aware forms from the same
    endpoint within minutes of each other -- for example
    ``"2026-08-25T03:14:10"`` (naive) and
    ``"2026-08-25T03:23:11+02:00"`` (offset-aware). **A naive value is
    interpreted as ``assume_tz`` (Europe/Warsaw, lorastats.pl's own local
    timezone by default), then normalized to UTC.** This is a documented
    assumption about lorastats.pl's local clock, not a protocol
    guarantee.

    Args:
        value: The raw timestamp string.
        assume_tz: Timezone to attach to a naive parse result before
            converting to UTC. ``None`` (the default) is
            :data:`LORASTATS_TIMEZONE`, loaded only for a naive value.

    Returns:
        A timezone-aware UTC datetime, or ``None`` when ``value`` is not
        a ``str``, does not parse as ISO 8601, cannot be converted to UTC
        (an instant at the very edge of the representable range, such as
        a naive ``"0001-01-01T00:00:00"``), or falls within a day of
        either end of that range (see :data:`_RENDERABLE_MIN`).

    Raises:
        ConfigError: If a naive value needs :data:`LORASTATS_TIMEZONE` and
            the system has no time zone data for it.
    """
    if not isinstance(value, str):
        return None
    token = value.strip()
    if not token:
        return None
    if token.endswith("Z"):
        token = f"{token[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(token)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=assume_tz or lorastats_naive_tz())
    try:
        utc = parsed.astimezone(UTC)
    except OverflowError:
        return None
    return _renderable_or_none(utc)


def coerce_float(value: object) -> float | None:
    """Coerce a loosely-typed JSON value to a finite ``float``.

    Accepts a plain ``int``/``float`` (rejecting ``bool``) or a numeric
    ``str``. Exists because loranet.pl reports ``voltage`` and ``chUtil``
    as *either* ``int`` or ``float``.

    Args:
        value: The raw value.

    Returns:
        The coerced ``float``, or ``None`` when ``value`` cannot be
        confidently coerced or the result is not finite.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        try:
            result = float(value)
        except OverflowError:  # an int too large for a float
            return None
        return result if math.isfinite(result) else None
    if isinstance(value, str):
        token = value.strip()
        if not token:
            return None
        try:
            result = float(token)
        except ValueError:
            return None
        return result if math.isfinite(result) else None
    return None


def json_number(value: object) -> float | None:
    """Read a stored JSON number (not a ``bool``) as a ``float``, never raising.

    An integer too large for a ``float`` reads as an infinity of its sign,
    what the same number written with an exponent (``1e400``) decodes to.

    Args:
        value: The decoded JSON value.

    Returns:
        The number, or ``None`` when ``value`` is not one.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        return float(value)
    except OverflowError:  # an int too large for a float
        return math.inf if value > 0 else -math.inf


def coerce_int(value: object) -> int | None:
    """Coerce a loosely-typed JSON value to an ``int``.

    Accepts a plain ``int`` (rejecting ``bool``) or an all-ASCII-digit
    ``str``.

    Args:
        value: The raw value.

    Returns:
        The coerced ``int``, or ``None`` when ``value`` cannot be
        confidently coerced.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        token = value.strip()
        if token.isascii() and token.isdigit():
            try:
                return int(token)
            except ValueError:  # more digits than int max-str-digits allows
                return None
        return None
    return None


def coerce_str(value: object) -> str | None:
    """Coerce a loosely-typed JSON value to a non-blank ``str``.

    Args:
        value: The raw value.

    Returns:
        ``value`` stripped and passed through
        :func:`~meshprovision.termsafe.terminal_safe` -- every field this
        helper produces is display-only and sourced from the public
        loranet/lorastats HTTP APIs -- or ``None`` when ``value`` is not
        a ``str`` or is blank after stripping.
    """
    if isinstance(value, str):
        token = value.strip()
        return terminal_safe(token) if token else None
    return None

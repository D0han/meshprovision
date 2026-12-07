"""``LoranetSource``: the loranet.pl ``nodes.json`` dump as a ``DataSource``.

https://loranet.pl/nodes.json is a single JSON **object** keyed by decimal
node id (verified: 13,134 entries, 12.7 MB at design time -- not a list),
holding a snapshot of every node loranet.pl has heard. This module fetches
it once per process (memoized on the instance, and cached on disk by the
injected :class:`~meshprovision.cache.http.CachedHTTPClient` -- the cache
layer is load-bearing here, not a nicety), indexes it by decimal id, and
maps each entry into a normalized
:class:`~meshprovision.datasources.models.NodeObservation`.

An entry's ``neighbors`` list (``{"<decimal id>": {"snr": ..., "updated":
<epoch>}}``, what the node last reported hearing) is parsed apart, on
request, by :func:`parse_neighbors` (:meth:`LoranetSource.reported_neighbors`).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from pydantic import ValidationError

from meshprovision.datasources.base import SOURCE_LORANET, BaseHTTPDataSource, require_json_object
from meshprovision.datasources.models import (
    LAST_SEEN_FUTURE_SKEW,
    MAX_SEEN_BY_TOPICS,
    MAX_UPTIME_SECONDS,
    CoercionTracker,
    NodeObservation,
    coerce_float,
    coerce_int,
    coerce_str,
    e7_to_degrees,
    parse_epoch,
)
from meshprovision.enums import EnumTable, hw_model_table, region_table, role_table
from meshprovision.errors import EnumMappingError, InvalidResponseError, NodeIdError
from meshprovision.nodeid import NodeId

if TYPE_CHECKING:
    from meshprovision.cache.http import CachedHTTPClient

__all__ = [
    "LORANET_MIN_TTL_SECONDS",
    "LORANET_NODES_URL",
    "MAX_REPORTED_NEIGHBORS",
    "LoranetSource",
    "ReportedNeighbor",
    "parse_neighbors",
    "parse_node",
]

_logger = logging.getLogger(__name__)

LORANET_NODES_URL: Final[str] = "https://loranet.pl/nodes.json"
"""The loranet.pl node dump endpoint."""

LORANET_MIN_TTL_SECONDS: Final[float] = 60.0
"""Shortest time the loranet.pl dump is reused, whatever the client's TTL.

The dump is ~13 MB; with this floor, ``--cache-ttl 0`` and a short
``--watch`` poll still download it at most once a minute (``--no-cache``
still forces a fresh fetch)."""

MAX_REPORTED_NEIGHBORS: Final[int] = 64
"""The most neighbours kept from one node's ``neighbors`` list."""

_MILLISECONDS_ABOVE: Final[float] = 1e11
"""An epoch value above this is in milliseconds (1e11 s is the year 5138)."""

_MAX_ENUM_TEXT: Final[int] = 64
"""Longest unrecognised role/hardware model/region text kept from the dump."""

_LATITUDE_LIMIT: Final[float] = 90.0
_LONGITUDE_LIMIT: Final[float] = 180.0

_PARSE_NODE_EXCEPTIONS: Final[tuple[type[Exception], ...]] = (
    ValueError,
    TypeError,
    KeyError,
    NodeIdError,
    EnumMappingError,
    ValidationError,
)
"""Exception types :meth:`LoranetSource.fetch_all`/``fetch_nodes`` tolerate
per malformed entry, logging and skipping rather than failing the whole
13k-entry batch for one bad node."""

_NEIGHBOR_EXCEPTIONS: Final[tuple[type[Exception], ...]] = (
    *_PARSE_NODE_EXCEPTIONS,
    ArithmeticError,
)
"""What one ``neighbors`` entry may raise and is skipped for (an overflowing number too)."""


@dataclass(frozen=True, slots=True)
class ReportedNeighbor:
    """A neighbour one node reported hearing, as loranet last had it.

    Attributes:
        node: The neighbour.
        snr: The SNR it was heard with, when reported.
        updated: When the report was made, epoch seconds.
    """

    node: NodeId
    snr: float | None
    updated: float


def _neighbor(key: object, value: object) -> ReportedNeighbor | None:
    """Parse one ``neighbors`` entry, or ``None`` when it is unusable."""
    if not isinstance(key, str) or not isinstance(value, Mapping):
        return None
    try:
        node = NodeId.from_decimal(key)
    except NodeIdError:
        return None
    raw = value.get("updated")
    if isinstance(raw, int | float) and not isinstance(raw, bool) and raw > _MILLISECONDS_ABOVE:
        try:
            raw = raw / 1000
        except OverflowError:  # an integer too large for a float
            return None
    updated = parse_epoch(raw)
    if updated is None:
        return None
    return ReportedNeighbor(node, coerce_float(value.get("snr")), updated.timestamp())


def parse_neighbors(payload: object) -> tuple[ReportedNeighbor, ...]:
    """Parse a loranet entry's ``neighbors`` list, inventing nothing.

    Args:
        payload: The raw ``neighbors`` value.

    Returns:
        The usable entries (a decimal node id, an ``updated`` epoch time in
        seconds or milliseconds; ``snr`` optional; an entry that fails to
        parse in any way is skipped), the first
        :data:`MAX_REPORTED_NEIGHBORS` in the list's order; empty for
        anything that is not an object.
    """
    if not isinstance(payload, Mapping):
        return ()
    found = []
    for key, value in payload.items():
        try:
            neighbor = _neighbor(key, value)
        except _NEIGHBOR_EXCEPTIONS as exc:  # one bad entry never fails the rest
            _logger.debug("skipping loranet neighbour entry %r: %s", key, exc)
            continue
        if neighbor is not None:
            found.append(neighbor)
            if len(found) == MAX_REPORTED_NEIGHBORS:
                break
    return tuple(found)


class LoranetSource(BaseHTTPDataSource):
    """Data source backed by loranet.pl's bulk ``nodes.json`` dump.

    Unlike lorastats, loranet has no per-node query endpoint: every fetch
    (of even a single node) requires the full ~12.7 MB dump, so this
    class fetches it once and memoizes the decoded index on the instance;
    pass ``force_refresh=True`` to bypass both the memo and the HTTP cache
    read.
    """

    def __init__(self, client: CachedHTTPClient, *, url: str = LORANET_NODES_URL) -> None:
        """Initialize the source.

        Args:
            client: The cache-backed HTTP client to fetch through.
            url: The node dump URL. Overridable for tests.
        """
        super().__init__(client, source_name=SOURCE_LORANET)
        self._url = url
        self._index: Mapping[str, Any] | None = None
        self._index_fetched_at: float | None = None

    def raw_index(self, *, force_refresh: bool | None = None) -> Mapping[str, Any]:
        """Return the decoded dump, fetching (and memoizing) it if needed.

        Args:
            force_refresh: When true, bypasses both the in-memory memo
                and the on-disk HTTP cache read (the fetched response is
                still written back to the on-disk cache either way).
                Otherwise a cached dump is reused for the client's TTL,
                but at least :data:`LORANET_MIN_TTL_SECONDS`.

        Returns:
            The decoded dump: an object keyed by decimal node id string.

        Raises:
            meshprovision.errors.InvalidResponseError: If the response
                does not parse as JSON, parses as something other than a
                JSON object, is an empty object, or is non-empty but none
                of its keys parse as a decimal node id (the dump format
                may have changed).
            meshprovision.errors.HttpError: If the request itself fails.
        """
        if self._index is not None and not force_refresh:
            # The in-memory memo means get_json() -- and so
            # last_fetch_data_as_of -- is never touched on this path;
            # re-apply the fetch time captured when the memo was built so
            # a caller (via fetch_all/fetch_nodes) still learns when this
            # data actually came off the wire, not "no HTTP request was
            # made" (None).
            self._last_fetch_data_as_of = self._index_fetched_at
            return self._index
        payload = self.get_json(
            self._url,
            ttl=max(self._client.ttl, LORANET_MIN_TTL_SECONDS),
            force_refresh=force_refresh,
            validate=self._validate_dump,
        )
        index = require_json_object(payload, url=self._url, source=self.name)
        self._index = index
        self._index_fetched_at = self._last_fetch_data_as_of
        return index

    def fetch_all(self, *, force_refresh: bool | None = None) -> dict[NodeId, NodeObservation]:
        """Parse every entry in the dump into a normalized observation.

        A single malformed key or entry is logged and skipped rather than
        failing the whole 13k-entry batch; :attr:`last_fetch_skipped` is
        set to how many were skipped by this call.
        :attr:`last_fetch_data_as_of` is set to when the dump itself was
        fetched (see :meth:`raw_index`), whether that was a fresh
        request or the in-process memo.

        Args:
            force_refresh: Forwarded to :meth:`raw_index`.

        Returns:
            A mapping from every successfully parsed node id to its
            observation.
        """
        self._begin_fetch()
        index = self.raw_index(force_refresh=force_refresh)
        observed_at = datetime.now(tz=UTC)
        result: dict[NodeId, NodeObservation] = {}
        skipped = 0
        tracker = CoercionTracker()
        for key, payload in index.items():
            node_id = self._parse_key(key)
            if node_id is None:
                skipped += 1
                continue
            observation = self._parse_entry(
                node_id, key, payload, observed_at=observed_at, coercion_tracker=tracker
            )
            if observation is None:
                skipped += 1
                continue
            result[node_id] = observation
        self._last_fetch_skipped = skipped
        self._last_fetch_field_coercions = tracker.failures
        return result

    def fetch_nodes(
        self, ids: Collection[NodeId], *, force_refresh: bool | None = None
    ) -> dict[NodeId, NodeObservation]:
        """Fetch normalized observations for the given node ids.

        Fetches the dump once (memoized) regardless of how many ids are
        requested, then looks each one up by its decimal form. An id
        absent from the dump -- its key is not in the index at all -- is
        simply omitted from the result -- never an error, and never
        counted in :attr:`last_fetch_skipped`. A key that *is* present
        but maps to a JSON ``null`` is a different case: the entry was
        there and failed to parse, so it is counted the same as any
        other malformed entry (see :meth:`_parse_entry`, which rejects
        anything that isn't a JSON object -- ``None`` included).
        :attr:`last_fetch_skipped` is set to the number of *requested*
        ids whose entry was present but failed to parse.
        :attr:`last_fetch_data_as_of` is set to when the dump itself was
        fetched (see :meth:`raw_index`), whether that was a fresh
        request or the in-process memo.

        Args:
            ids: The node ids to look up.
            force_refresh: Forwarded to :meth:`raw_index`.

        Returns:
            A mapping from every requested id that was found (and parsed
            successfully) to its observation.
        """
        self._begin_fetch()
        index = self.raw_index(force_refresh=force_refresh)
        observed_at = datetime.now(tz=UTC)
        result: dict[NodeId, NodeObservation] = {}
        skipped = 0
        tracker = CoercionTracker()
        for node_id in ids:
            key = node_id.decimal
            if key not in index:
                continue
            observation = self._parse_entry(
                node_id, key, index[key], observed_at=observed_at, coercion_tracker=tracker
            )
            if observation is None:
                skipped += 1
                continue
            result[node_id] = observation
        self._last_fetch_skipped = skipped
        self._last_fetch_field_coercions = tracker.failures
        return result

    def reported_neighbors(
        self, ids: Collection[NodeId], *, force_refresh: bool | None = None
    ) -> dict[NodeId, tuple[ReportedNeighbor, ...]]:
        """Return the neighbour lists the given nodes reported, from the same dump.

        Args:
            ids: The node ids to look up.
            force_refresh: Forwarded to :meth:`raw_index`.

        Returns:
            Each requested node that has a non-empty, usable list.
        """
        index = self.raw_index(force_refresh=force_refresh)
        found: dict[NodeId, tuple[ReportedNeighbor, ...]] = {}
        for node_id in ids:
            entry = index.get(node_id.decimal)
            if isinstance(entry, Mapping):
                neighbors = parse_neighbors(entry.get("neighbors"))
                if neighbors:
                    found[node_id] = neighbors
        return found

    def _validate_dump(self, payload: object) -> None:
        """Reject a dump that is not a usable node index (see :meth:`_check_dump_shape`).

        Args:
            payload: The decoded response body.

        Raises:
            meshprovision.errors.InvalidResponseError: If ``payload`` is not
                a JSON object, or fails :meth:`_check_dump_shape`.
        """
        index = require_json_object(payload, url=self._url, source=self.name)
        self._check_dump_shape(index, url=self._url, source=self.name)

    @staticmethod
    def _check_dump_shape(index: Mapping[str, Any], *, url: str, source: str) -> None:
        """Reject a dump that is empty or whose keys aren't decimal node ids.

        Called from :meth:`_validate_dump` (``raw_index``'s ``get_json``
        validator) after :func:`require_json_object` succeeds but before
        the index is memoized, so a bad dump is never cached -- not in the
        in-memory memo, and ``get_json`` evicts it from the on-disk cache
        -- and a subsequent successful fetch (e.g. after the upstream API
        recovers) is never blocked by a stale bad-shape entry.

        Args:
            index: The decoded dump, already known to be a JSON object.
            url: The request URL, for the error message.
            source: The short source name, for the error message.

        Raises:
            meshprovision.errors.InvalidResponseError: If ``index`` is
                empty, or if none of its keys parse as a decimal node id.
        """
        if not index:
            raise InvalidResponseError(
                f"The loranet dump from {url} is empty", url=url, source=source
            )
        if not any(LoranetSource._is_decimal_key(key) for key in index):
            first_key = next(iter(index))
            raise InvalidResponseError(
                f"None of the {len(index)} keys in the loranet dump are decimal "
                f"node ids (e.g. {first_key!r}); the dump format may have changed",
                url=url,
                source=source,
            )

    @staticmethod
    def _is_decimal_key(key: str) -> bool:
        """Return whether ``key`` parses as a decimal node id.

        Deliberately does not reuse :meth:`_parse_key`, to avoid logging
        one DEBUG line per key when scanning a whole dump's keys.

        Args:
            key: The raw JSON object key.

        Returns:
            ``True`` if ``key`` parses via :meth:`NodeId.from_decimal`.
        """
        try:
            NodeId.from_decimal(key)
        except NodeIdError:
            return False
        else:
            return True

    @staticmethod
    def _parse_key(key: str) -> NodeId | None:
        """Parse a dump's decimal-string key into a :class:`NodeId`.

        Uses the explicit :meth:`NodeId.from_decimal` constructor, never
        the ``parse`` heuristic -- an 8-digit decimal key would otherwise
        be misread as hex.

        Args:
            key: The raw JSON object key.

        Returns:
            The parsed :class:`NodeId`, or ``None`` (logged at DEBUG) if
            ``key`` is not a valid decimal node id.
        """
        try:
            return NodeId.from_decimal(key)
        except NodeIdError:
            _logger.debug("skipping loranet entry with unparsable decimal key %r", key)
            return None

    @staticmethod
    def _parse_entry(
        node_id: NodeId,
        key: str,
        payload: object,
        *,
        observed_at: datetime,
        coercion_tracker: CoercionTracker,
    ) -> NodeObservation | None:
        """Parse one dump entry, tolerating a malformed payload.

        Args:
            node_id: The already-parsed id for this entry.
            key: The raw dump key, for logging.
            payload: The raw per-node payload; expected to be a JSON
                object.
            observed_at: Timestamp to stamp the observation with.
            coercion_tracker: Forwarded to :func:`parse_node`, shared
                across every entry in one fetch.

        Returns:
            The parsed observation, or ``None`` (logged at WARNING) when
            ``payload`` is not an object or fails to parse.
        """
        if not isinstance(payload, dict):
            _logger.warning("skipping loranet node %s: payload is not a JSON object", key)
            return None
        try:
            return parse_node(
                node_id, payload, observed_at=observed_at, coercion_tracker=coercion_tracker
            )
        except _PARSE_NODE_EXCEPTIONS as exc:
            _logger.warning("skipping loranet node %s: %s", key, exc)
            return None


def _typed_enum_raw(raw: object) -> str | int | None:
    """Return ``raw`` unchanged when it's a valid enum-lookup shape, else ``None``.

    A thin coercion-shaped wrapper around the type guard
    :func:`_resolve_enum_name`/:func:`_resolve_enum_value` already apply,
    so a single :class:`~meshprovision.datasources.models.CoercionTracker`
    call can cover both derived outputs (name and numeric value) for one
    raw payload field without double-counting.

    Args:
        raw: The raw payload value; expected ``str``/``int``, possibly
            absent.

    Returns:
        ``raw`` unchanged when it is a non-bool ``str``/``int``;
        ``None`` otherwise.
    """
    if raw is None or isinstance(raw, bool) or not isinstance(raw, str | int):
        return None
    return raw


def _resolve_enum_name(table: EnumTable, raw: object) -> str | None:
    """Resolve a loranet enum-like field to a canonical name, or the raw text.

    loranet.pl reports ``role``/``hwModel``/``region`` as protobuf names
    most of the time, but sometimes as stringified integers when loranet
    itself could not map them. ``try_name`` (never ``to_name``) is used
    so a value newer than the installed protobufs degrades to the raw
    text instead of raising. That text is shown in reports, so it is
    stripped and escaped like every other loranet text
    (:func:`~meshprovision.datasources.models.coerce_str`) and dropped
    past ``_MAX_ENUM_TEXT`` characters.

    Args:
        table: The enum table to resolve against.
        raw: The raw payload value; expected ``str``/``int``, possibly
            absent.

    Returns:
        The canonical name when resolvable; ``str(raw)`` stripped and
        escaped when ``raw`` is present but unresolvable; ``None`` when
        ``raw`` is absent, of an unsupported type, blank, or longer than
        ``_MAX_ENUM_TEXT`` characters once escaped.
    """
    if raw is None or isinstance(raw, bool) or not isinstance(raw, str | int):
        return None
    name = table.try_name(raw)
    if name is not None:
        return name
    text = coerce_str(str(raw))
    return text if text is not None and len(text) <= _MAX_ENUM_TEXT else None


def _resolve_enum_value(table: EnumTable, raw: object) -> int | None:
    """Resolve a loranet enum-like field to its numeric value, when known.

    Args:
        table: The enum table to resolve against.
        raw: The raw payload value; expected ``str``/``int``, possibly
            absent.

    Returns:
        The numeric value when resolvable; ``None`` otherwise (including
        when ``raw`` names a value newer than the installed protobufs).
    """
    if raw is None or isinstance(raw, bool) or not isinstance(raw, str | int):
        return None
    return table.try_value(raw)


def _is_map_topic(topic: str) -> bool:
    """Tell whether a ``seenBy`` topic is the map-report one, not a gateway's.

    loranet lists ``msh/<region>/2/map/`` (when the node last sent a map
    report) next to the gateways' ``msh/<region>/2/e/<channel>/!<id>`` topics.
    """
    return topic.rstrip("/").rsplit("/", 1)[-1] == "map"


def _is_own_topic(topic: str, node_id: NodeId) -> bool:
    """Tell whether a ``seenBy`` topic is the node uplinking its own packets."""
    return topic.rstrip("/").rsplit("/", 1)[-1] == f"!{node_id.hex}"


def _parse_seen_by(
    raw: object, tracker: CoercionTracker, node_id: NodeId, latest: datetime
) -> tuple[int | None, tuple[str, ...], tuple[datetime, ...], datetime | None, datetime | None]:
    """Derive ``neighbor_count``, ``seen_by``, its times, ``last_seen`` and the self uplink.

    Args:
        raw: The raw ``seenBy`` field; expected to be a JSON object
            mapping MQTT gateway topic to unix epoch seconds.
        tracker: Counts one coercion failure for the whole field -- not
            once per topic -- when ``raw`` is present but not a ``dict``,
            or when any of its values fails to parse via
            :func:`parse_epoch`. An absent (``None``) ``seenBy`` is not
            drift and is never counted.
        node_id: The node itself, whose own gateway topic is not another
            node hearing it.
        latest: The newest believable relay time; a later one (a gateway
            with a wrong clock) is left out of every result, as if the
            topic had no time, and is not counted as a coercion failure.

    Returns:
        A ``(neighbor_count, seen_by, seen_by_times, last_seen, self_uplink)``
        tuple, ``self_uplink`` being when the node's own topic last relayed it.
        All five stay ``(None, (), (), None, None)`` when ``raw`` is absent or
        not a ``dict``. The map-report topic (``.../map/``) is not a gateway
        and is left out of all of them (the map report time is read from
        ``lastMapReport``). The node's own topic (it uplinks its own packets)
        is no other node hearing it, so ``neighbor_count``, ``seen_by`` and
        ``seen_by_times`` leave it out, but its time still counts for
        ``last_seen`` (the node did send a packet). ``seen_by_times`` holds the parsed relay time of
        every topic (unparsable and future values left out), so the status
        report can count the topics seen within a day, a week and a month.
    """
    if raw is None:
        return None, (), (), None, None
    if not isinstance(raw, dict):
        tracker.record_failure()
        return None, (), (), None, None
    heard = {topic: value for topic, value in raw.items() if not _is_map_topic(str(topic))}
    gateways = {
        topic: value for topic, value in heard.items() if not _is_own_topic(str(topic), node_id)
    }
    neighbor_count = len(gateways)
    seen_by = tuple(sorted(str(topic) for topic in gateways))[:MAX_SEEN_BY_TOPICS]
    parsed = {topic: parse_epoch(value) for topic, value in heard.items()}
    if any(time is None for time in parsed.values()):
        tracker.record_failure()
    parsed = {topic: _not_after(time, latest) for topic, time in parsed.items()}
    times = tuple(t for topic in gateways if (t := parsed[topic]) is not None)
    last_seen = max((time for time in parsed.values() if time is not None), default=None)
    own = [t for topic in heard if _is_own_topic(str(topic), node_id) and (t := parsed[topic])]
    return neighbor_count, seen_by, times, last_seen, max(own, default=None)


def _not_after(time: datetime | None, latest: datetime) -> datetime | None:
    """Return ``time`` unless it is after ``latest``."""
    return time if time is not None and time <= latest else None


def _coerce_uptime(value: object) -> int | None:
    """Coerce a reported uptime to seconds within ``0..MAX_UPTIME_SECONDS``.

    The device sends a 32-bit count; a larger figure is a corrupt dump,
    and one past ``timedelta``'s range would crash ``mesh status``'s
    table where it is compared against the node's ``LastBoot``.

    Returns:
        The uptime, or ``None`` (a coercion failure) when it is not an
        integer in range.
    """
    seconds = coerce_int(value)
    return seconds if seconds is not None and 0 <= seconds <= MAX_UPTIME_SECONDS else None


def parse_node(
    node_id: NodeId,
    payload: Mapping[str, Any],
    *,
    observed_at: datetime,
    coercion_tracker: CoercionTracker | None = None,
) -> NodeObservation:
    """Map one loranet.pl ``nodes.json`` entry to a :class:`NodeObservation`.

    Args:
        node_id: The already-parsed id for this entry (from the dump's
            decimal key).
        payload: The per-node JSON object.
        observed_at: Timestamp to stamp the observation with.
        coercion_tracker: Accumulates a count of fields present in
            ``payload`` but not confidently coercible (see
            :class:`~meshprovision.datasources.models.CoercionTracker`).
            Defaults to a throwaway tracker when not given -- callers
            that want the count share one instance across every entry
            in a fetch.

    Returns:
        The normalized observation.

    Raises:
        ValueError: If a field's value is malformed in a way its
            coercion helper does not tolerate.
        TypeError: Likewise.
        pydantic.ValidationError: If the assembled fields fail
            :class:`NodeObservation`'s own validation.
    """
    tracker = coercion_tracker if coercion_tracker is not None else CoercionTracker()
    latitude = tracker.coerce(
        payload.get("latitude"), lambda raw: e7_to_degrees(raw, limit=_LATITUDE_LIMIT)
    )
    longitude = tracker.coerce(
        payload.get("longitude"), lambda raw: e7_to_degrees(raw, limit=_LONGITUDE_LIMIT)
    )
    if latitude == 0.0 and longitude == 0.0:
        # An unpositioned node reports (0, 0), not the Gulf of Guinea.
        latitude = None
        longitude = None

    # loranet.pl cannot have heard the node after it was read: a later time
    # is a wrong gateway or node clock and must not become last_seen, or a
    # merge (which drops a future last_seen whole) would forget the node's
    # genuine newest activity.
    latest = observed_at + LAST_SEEN_FUTURE_SKEW
    neighbor_count, seen_by, seen_by_times, seen_by_last_seen, self_uplink_seen = _parse_seen_by(
        payload.get("seenBy"), tracker, node_id, latest
    )
    last_device_metrics = tracker.coerce(payload.get("lastDeviceMetrics"), parse_epoch)
    last_map_report = tracker.coerce(payload.get("lastMapReport"), parse_epoch)
    # last_seen is documented as "the node's most recent activity," not
    # "the most recent seenBy relay" -- a device-metrics or map report is
    # just as much activity as being relayed by an MQTT gateway topic, and
    # ignoring them can report a node STALE/OFFLINE minutes after it was
    # genuinely active. last_boot is deliberately excluded: it's a
    # different signal (when the node last rebooted, not when it was last
    # seen) and lorastats' own last_boot is never folded into its last_seen
    # either.
    candidates = (seen_by_last_seen, last_device_metrics, last_map_report)
    last_seen = max((ts for ts in candidates if ts is not None and ts <= latest), default=None)

    raw_hw_model = tracker.coerce(payload.get("hwModel"), _typed_enum_raw)
    raw_role = tracker.coerce(payload.get("role"), _typed_enum_raw)
    raw_region = tracker.coerce(payload.get("region"), _typed_enum_raw)

    return NodeObservation(
        node_id=node_id,
        source=SOURCE_LORANET,
        observed_at=observed_at,
        short_name=tracker.coerce(payload.get("shortName"), coerce_str),
        long_name=tracker.coerce(payload.get("longName"), coerce_str),
        hw_model=_resolve_enum_name(hw_model_table(), raw_hw_model),
        hw_model_value=_resolve_enum_value(hw_model_table(), raw_hw_model),
        role=_resolve_enum_name(role_table(), raw_role),
        role_value=_resolve_enum_value(role_table(), raw_role),
        region=_resolve_enum_name(region_table(), raw_region),
        modem_preset=tracker.coerce(payload.get("modemPreset"), coerce_str),
        firmware_version=tracker.coerce(payload.get("fwVersion"), coerce_str),
        latitude=latitude,
        longitude=longitude,
        altitude=tracker.coerce(payload.get("altitude"), coerce_int),
        position_precision=tracker.coerce(payload.get("precision"), coerce_int),
        battery_level=tracker.coerce(payload.get("batteryLevel"), coerce_int),
        voltage=tracker.coerce(payload.get("voltage"), coerce_float),
        channel_utilization=tracker.coerce(payload.get("chUtil"), coerce_float),
        air_util_tx=tracker.coerce(payload.get("airUtilTx"), coerce_float),
        uptime_seconds=tracker.coerce(payload.get("uptime"), _coerce_uptime),
        online_local_nodes=tracker.coerce(payload.get("onlineLocalNodes"), coerce_int),
        neighbor_count=neighbor_count,
        seen_by=seen_by,
        seen_by_times=seen_by_times,
        self_uplink_seen=self_uplink_seen,
        last_seen=last_seen,
        last_device_metrics=last_device_metrics,
        last_map_report=last_map_report,
    )

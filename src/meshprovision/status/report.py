"""Read-only status orchestration: load, query, merge, and report.

This module is the only place that assembles a full
:class:`StatusReport`, and it is **strictly read-only**. It loads node
ids and records from the ODS database (load only, never save or
replace), queries both data sources through the cache layer, tolerates a
failing source without aborting the whole report, and hands the result
to :mod:`meshprovision.status.render` for presentation.

**The read-only guarantee, stated for both a human reviewer and a unit
test.** Nothing in this module may reference
``OdsDatabase.save``, ``OdsDatabase.replace``, ``NodeRepository.upsert``,
``NodeRepository.delete``, ``KeyRepository.upsert``, ``db.atomic_writer``,
``db.pending_keys``, or anything in
``meshprovision.provisioning.apply``, ``meshprovision.provisioning.
device_write``, or ``meshprovision.provisioning.repair``. An e2e test
asserts the **live** ODS file's mtime is unchanged across a full
``mesh status`` run, and a unit test
(``tests/unit/test_readonly_status_boundary.py``) walks this module's AST
for those operations -- both are expected to keep passing as this module
changes.
:func:`load_records` additionally asserts, defensively, that merely
loading the database never marks the in-memory session dirty.

None of this is contradicted by :func:`~meshprovision.db.ods
.load_database` best-effort refreshing the known-good safety copy in a
``backups/`` directory next to the database on every successful load,
including this module's own -- that is a side-channel copy elsewhere on
disk, never a write to ``OdsDatabase``'s in-memory state or the live
database file this module's own guarantee is about.

Besides the database, :func:`run_status` reads the per-node health
history files (:mod:`meshprovision.health.store`, never writing them) to
learn how often each node is heard, and the key data ``mesh network``
stored (:func:`~meshprovision.health.keys.stored_key_moves`, never
fetching or writing it) for the renumber hints.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Final

from meshprovision.cache.http import CachedHTTPClient
from meshprovision.config.settings import Settings
from meshprovision.datasources.base import SOURCE_LORANET, SOURCE_LORASTATS, DataSource
from meshprovision.datasources.loranet import LoranetSource
from meshprovision.datasources.lorastats import LorastatsSource
from meshprovision.datasources.lorastats_regions import RegionList
from meshprovision.datasources.models import NodeObservation
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME, RegionMemo
from meshprovision.db.nodes import NodeRecord, NodeRepository
from meshprovision.db.ods import OdsDatabase
from meshprovision.errors import DataSourceError, DbIntegrityError, ExitCode
from meshprovision.health.keys import stored_key_moves
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.network.keycheck import KeyMove
from meshprovision.nodeid import NodeId
from meshprovision.status.cadence import CadenceHint, learned_interval
from meshprovision.status.fleets import FleetScope
from meshprovision.status.merge import (
    SOURCE_PRIORITY,
    Availability,
    MergedNode,
    Thresholds,
    merge_all,
)
from meshprovision.status.timefmt import format_local
from meshprovision.status.watch import is_alarming, stale_critical

__all__ = [
    "CollectedObservations",
    "SourceFailure",
    "StatusOptions",
    "StatusReport",
    "build_report",
    "collect_observations",
    "learned_intervals",
    "load_records",
    "run_status",
]

_logger = logging.getLogger(__name__)

_ALL_AVAILABILITIES: Final[tuple[Availability, ...]] = tuple(Availability)


@dataclass(frozen=True, slots=True)
class SourceFailure:
    """One data source's failure while collecting observations for a report.

    Attributes:
        source: The failing source's short name (for example
            ``"loranet"``, ``"lorastats"``).
        message: The underlying error's human-readable message.
        hint: The underlying error's actionable hint, when it had one.
    """

    source: str
    message: str
    hint: str | None = None


@dataclass(frozen=True, slots=True)
class CollectedObservations:
    """The result of one :func:`collect_observations` call.

    Attributes:
        observations: Per-source observation maps, keyed by source name
            (a source that failed entirely is simply absent).
        failures: Every source that failed during collection, in the
            order they were queried.
        skipped_entries: Per-source count of entries a *successful*
            source fetched but could not parse, omitting any source with
            a count of zero.
        field_coercions: Per-source count of individual fields a
            *successful* source could not coerce, omitting any source
            with a count of zero.
        data_as_of: Per-source timestamp of when the data behind this
            run was actually fetched from the network -- for a cache
            hit, the *original* fetch time, not "now"; the oldest such
            timestamp when a source's fetch spanned more than one HTTP
            request. Omits a source that made no HTTP request at all
            (it failed before issuing one, or was not queried).
    """

    observations: dict[str, dict[NodeId, NodeObservation]]
    failures: tuple[SourceFailure, ...]
    skipped_entries: dict[str, int]
    field_coercions: dict[str, int]
    data_as_of: dict[str, datetime]


@dataclass(frozen=True, slots=True)
class StatusOptions:
    """Everything that shapes one ``mesh status`` run.

    Attributes:
        thresholds: Age boundaries used to classify node availability.
        force_refresh: Whether to bypass the HTTP cache read for this
            run (the fetched response is still written back to the
            cache either way).
        sources: Which data sources to query, by short name. Defaults to
            both, in :data:`~meshprovision.status.merge.SOURCE_PRIORITY`
            order.
        regions: The lorastats region list to query. Empty means the
            list ``region_list`` gives.
        node_ids: Which nodes to report on. An empty tuple means every
            node in the database.
        region_list: Where the lorastats regions come from when
            ``regions`` is empty. One instance loads the list once, so the
            CLI shares one across ``--watch`` polls; ``None`` means a new
            :class:`~meshprovision.datasources.lorastats_regions.RegionList`
            per run (cached list, else lorastats.pl's page).
        expected_interval: Every reported node's expected interval
            (``--expected-interval``); ``None`` resolves it per node (see
            :mod:`meshprovision.status.cadence`).
        template_interval: The provisioning template's node-info
            interval, used for template-managed nodes; ``None`` when no
            template was read.
        template_preset: The template's modem preset, shown for a
            template-managed node no source reports one for.
        fleets: Which fleets to report on, the interval and preset of each
            one's own template, which replace the template's for its
            nodes, and its default ``watch`` level.
    """

    thresholds: Thresholds = field(default_factory=Thresholds)
    force_refresh: bool = False
    sources: tuple[str, ...] = SOURCE_PRIORITY
    regions: tuple[str, ...] = ()
    node_ids: tuple[NodeId, ...] = ()
    region_list: RegionList | None = None
    expected_interval: timedelta | None = None
    template_interval: timedelta | None = None
    template_preset: str | None = None
    fleets: FleetScope = field(default_factory=FleetScope)


_DEFAULT_STATUS_OPTIONS: Final[StatusOptions] = StatusOptions()
"""Module-level singleton default for the ``options`` parameter below --
avoids constructing a fresh :class:`StatusOptions` on every call/def
evaluation (``StatusOptions`` is immutable, so sharing one instance is
always safe)."""


@dataclass(frozen=True, slots=True)
class StatusReport:
    """The full result of one ``mesh status`` run.

    Attributes:
        generated_at: When this report was assembled. Timezone-aware.
        nodes: Every reported node's merged view, in the database's
            canonical row order (sorted by ``long_name``, see
            :mod:`meshprovision.db.sorting`).
        thresholds: The age boundaries used to classify availability.
        failures: Data sources that failed during collection, if any.
        skipped_entries: Per-source count of entries a *successful*
            source fetched but could not parse, keyed by source name.
            Omits any source with a count of zero. Distinct from
            :attr:`failures`: the source ran and returned real data, it
            just silently dropped some of it -- without this, a mass
            parse-failure (an upstream schema change, for example) is
            indistinguishable from those nodes simply being offline.
        field_coercions: Per-source count of individual *fields* (within
            otherwise-successfully-parsed entries) whose raw value was
            present but a ``coerce_*`` helper could not confidently
            coerce it, keyed by source name. Omits any source with a
            count of zero. Distinct from :attr:`skipped_entries`: the
            entry itself parsed fine, just one field within it didn't --
            without this, a source silently zeroing out one field
            fleet-wide (an upstream schema rename, for example) is
            invisible.
        data_as_of: Per-source timestamp of when that source's data was
            actually fetched from the network -- for a cache hit, the
            *original* fetch time, not "now" -- keyed by source name.
            Omits a source that made no HTTP request (it failed before
            issuing one, or was not queried). Surfaced in
            :meth:`summary` so an operator can tell how stale the report
            is without cross-referencing the HTTP cache.
        cache_hits: Cache hits accumulated by the underlying HTTP client
            during this run.
        cache_misses: Cache misses accumulated by the underlying HTTP
            client during this run.
        network_requests: Actual network requests made by the underlying
            HTTP client during this run (including retries).
        archived_count: How many records in the database are archived
            (via ``mesh db forget``) -- independent of whether any of
            them are among :attr:`nodes`. Lets a zero-node report
            distinguish "the database is genuinely empty" from "every
            node in it is archived," which :func:`~meshprovision.status.
            render.build_table` needs for an honest empty-state message.
        renumber: The reported nodes the stored ``mesh network`` key data
            hears on their firmware 2.8 key-derived id, by old id (see
            :func:`~meshprovision.network.keycheck.key_moves`): a hint to
            run ``mesh db renumber``, never counted in the exit code.
        command_options: The global ``mesh`` options (``--db-path`` and
            the like, as given on the command line) the hints' commands
            repeat, in the text and in ``--json``; ``""`` for none.
        fleets: The fleets the report was limited to, empty for no limit.
        observations: What each source said of the reported nodes, as fetched; not rendered.
    """

    generated_at: datetime
    nodes: tuple[MergedNode, ...]
    thresholds: Thresholds
    failures: tuple[SourceFailure, ...] = ()
    skipped_entries: Mapping[str, int] = field(default_factory=dict)
    field_coercions: Mapping[str, int] = field(default_factory=dict)
    data_as_of: Mapping[str, datetime] = field(default_factory=dict)
    cache_hits: int = 0
    cache_misses: int = 0
    network_requests: int = 0
    archived_count: int = 0
    renumber: tuple[KeyMove, ...] = ()
    command_options: str = ""
    fleets: tuple[str, ...] = ()
    observations: tuple[NodeObservation, ...] = field(default=(), repr=False)

    @property
    def counts(self) -> Mapping[Availability, int]:
        """Node counts broken down by availability.

        Returns:
            A mapping with every :class:`~meshprovision.status.merge.
            Availability` member present (zero-filled when a category has
            no members), in :class:`Availability` declaration order.
        """
        counts: dict[Availability, int] = dict.fromkeys(_ALL_AVAILABILITIES, 0)
        for node in self.nodes:
            counts[node.availability] += 1
        return MappingProxyType(counts)

    @property
    def has_alarm(self) -> bool:
        """Whether any reported node's state counts in the exit code.

        Returns:
            ``True`` if :func:`~meshprovision.status.watch.is_alarming` says
            so of one: by default an offline or :attr:`unseen` one.
        """
        return any(is_alarming(node) for node in self.nodes)

    @property
    def unseen(self) -> int:
        """How many reported database nodes no source gives a last-seen time for.

        Returns:
            The nodes classified
            :attr:`~meshprovision.status.merge.Availability.UNKNOWN` (no
            source observed them, or none that did says when they were
            last seen) whose database record is not archived; a ``--node``
            that is not in the database, or is archived, is not counted.
        """
        return sum(
            1
            for node in self.nodes
            if node.availability is Availability.UNKNOWN and node.in_active_database
        )

    def exit_code(self, *, fail_on_offline: bool = True) -> int:
        """Compute the process exit code the ``mesh status`` CLI should return.

        A source failure, a source silently skipping an entry it could
        not parse, or a source silently failing to coerce one field of
        an otherwise-parsed entry, always degrades the exit code, since
        a status report built from an incomplete or partially-dropped
        source is not fully trustworthy either way. A node's own state
        (:attr:`has_alarm`: offline, a database node without a last-seen
        time, or a stale critical one; never a quiet one's) only does so
        when ``fail_on_offline`` is true.

        No magnitude threshold on :attr:`skipped_entries`/
        :attr:`field_coercions`: even a single skipped entry or
        miscoerced field marks the run degraded, deliberately matching
        how :attr:`has_alarm`/:attr:`failures` already work -- neither
        distinguishes "one offline node" from "the whole fleet is
        offline" either. This module's :func:`collect_observations` is
        always called with the operator's own (often small) fleet's ids,
        never a source's full upstream dump, so one skipped entry is
        already a meaningfully large fraction for a typical fleet size,
        not noise to be filtered. The exact counts remain visible in
        :attr:`skipped_entries`/:attr:`field_coercions` for a caller
        that wants to judge magnitude itself (a `--json` consumer, for
        example).

        Args:
            fail_on_offline: Whether a node's state should count as
                degraded for this call.

        Returns:
            :attr:`~meshprovision.errors.ExitCode.STATUS_DEGRADED` when
            degraded; :attr:`~meshprovision.errors.ExitCode.OK` otherwise.
        """
        if self._is_degraded(fail_on_offline=fail_on_offline):
            return int(ExitCode.STATUS_DEGRADED)
        return int(ExitCode.OK)

    def _is_degraded(self, *, fail_on_offline: bool) -> bool:
        """The degraded-run rule behind :meth:`exit_code`.

        Args:
            fail_on_offline: Whether a node's state counts as degraded.

        Returns:
            ``True`` if any source failed, skipped an entry or failed to
            coerce a field, or (when ``fail_on_offline``) :attr:`has_alarm`.
        """
        return (
            bool(self.failures)
            or bool(self.skipped_entries)
            or bool(self.field_coercions)
            or (fail_on_offline and self.has_alarm)
        )

    def summary(self) -> str:
        """Render a one-line human-readable summary of this report.

        Returns:
            For example ``"5 node(s): 3 online, 1 stale, 0 offline, 1
            unknown; 1 database node(s) without a last-seen time; data as
            of loranet 14:28:03 CEST, lorastats 14:32:10 CEST; 1 source
            failure(s); 12 unparsable entrie(s) from loranet"``. The
            ``without a last-seen time`` clause (:attr:`unseen`) is omitted
            when there is none, like one for stale critical nodes (they
            count in the exit code), and the ``data as of`` clause entirely when
            :attr:`data_as_of` is empty (every source failed before issuing
            a request, or none were queried).
        """
        counts = self.counts
        breakdown = ", ".join(f"{counts[avail]} {avail.value}" for avail in _ALL_AVAILABILITIES)
        text = f"{len(self.nodes)} node(s): {breakdown}"
        if self.unseen:
            text += f"; {self.unseen} database node(s) without a last-seen time"
        if stale := stale_critical(self.nodes):
            text += f"; {stale} stale critical node(s)"
        if self.data_as_of:
            # Each entry states its own zone (never a single trailing
            # abbreviation derived from generated_at): a cached entry's
            # fetched_at can predate the most recent DST transition,
            # making a shared header-style zone wrong for it -- the same
            # class of bug status/render.py's Timestamp column had (see
            # Round 35's status-reporting review, Finding 1, whose fix
            # this mirrors for Finding 2).
            parts = ", ".join(
                f"{source} "
                f"{format_local(timestamp, reference=self.generated_at, include_zone=True)}"
                for source, timestamp in self.data_as_of.items()
            )
            text += f"; data as of {parts}"
        if self.failures:
            text += f"; {len(self.failures)} source failure(s)"
        if self.skipped_entries:
            parts = ", ".join(
                f"{count} from {source}" for source, count in self.skipped_entries.items()
            )
            total = sum(self.skipped_entries.values())
            text += f"; {total} unparsable entrie(s) ({parts})"
        if self.field_coercions:
            parts = ", ".join(
                f"{count} from {source}" for source, count in self.field_coercions.items()
            )
            total = sum(self.field_coercions.values())
            text += f"; {total} uncoercible field(s) ({parts})"
        return text


def load_records(db_path: Path) -> dict[NodeId, NodeRecord]:
    """Load every node record from the ODS database, strictly read-only.

    Deliberately does not take the cross-process write lock (see
    :mod:`meshprovision.db.locking`): every write replaces the database
    with a single ``os.replace``, so a reader here always sees a complete
    pre- or post-write file, and taking a lock would only make `mesh
    status` block behind a long-running `mesh provision`.

    Args:
        db_path: Path to the ``.ods`` database file.

    Returns:
        A mapping from each node's id to its record, in the database's
        canonical row order (a plain ``dict``'s insertion order,
        following :mod:`meshprovision.db.sorting`'s sort by
        ``long_name`` -- this function never re-sorts it itself).

    Raises:
        meshprovision.errors.SchemaError: If the file cannot be read or
            does not match the expected schema.
        meshprovision.errors.DbValidationError: If any cell fails
            validation.
        meshprovision.errors.DuplicateNodeError: If a ``node_id`` value
            repeats.
        DbIntegrityError: If a cached derived value disagrees with its
            recomputed value while loading, or -- defensively -- if
            merely loading the database somehow marked the in-memory
            session dirty.
    """
    db = OdsDatabase(db_path)
    db.load()
    repo = NodeRepository(db)
    records = {rec.node: rec for rec in repo.all()}
    if db.dirty():
        raise DbIntegrityError(
            "Loading the database marked it dirty; refusing to continue in read-only mode",
            sheet=None,
            cell=None,
        )
    return records


def collect_observations(
    sources: Sequence[DataSource], ids: Sequence[NodeId], *, force_refresh: bool = False
) -> CollectedObservations:
    """Query every source for the given node ids, tolerating a failing source.

    A source that raises :class:`~meshprovision.errors.DataSourceError`
    (covering ``HttpError``, ``RateLimitError``, ``InvalidResponseError``,
    ``CacheError``, ``NodeNotFoundError``) is recorded as a
    :class:`SourceFailure` and skipped; the remaining sources still run.
    One dead source degrades the report, it never aborts it.
    :class:`~meshprovision.errors.MissingContactError` (a
    :class:`~meshprovision.errors.ConfigError`, not a
    :class:`~meshprovision.errors.DataSourceError`) is deliberately not
    caught here: an unset ``MESHPROVISION_CONTACT`` is a configuration
    failure the operator must fix, so it propagates to the caller.

    A source that *succeeds* but cannot parse every entry it fetched
    (see :attr:`~meshprovision.datasources.base.DataSource.last_fetch_skipped`)
    is a different, quieter failure mode than a `SourceFailure` -- the
    source runs, returns real data, and just silently drops some of it.
    Without surfacing that count, a mass parse-failure (an upstream
    schema change, for example) looks identical to those nodes simply
    being offline.

    Also collects each successful source's
    :attr:`~meshprovision.datasources.base.DataSource.last_fetch_data_as_of`
    into :attr:`CollectedObservations.data_as_of` -- when the data behind
    that source's contribution was actually pulled off the network (the
    original fetch time on a cache hit, not "now"), so a report can state
    how stale its data really is instead of implying every run reflects
    the current instant.

    Args:
        sources: The data sources to query, in the order they were
            configured.
        ids: The node ids to fetch observations for.
        force_refresh: Forwarded to each source's ``fetch_nodes`` call.

    Returns:
        The collected observations, failures, and per-source diagnostic
        counts. See :class:`CollectedObservations`.
    """
    observations: dict[str, dict[NodeId, NodeObservation]] = {}
    failures: list[SourceFailure] = []
    skipped: dict[str, int] = {}
    field_coercions: dict[str, int] = {}
    data_as_of: dict[str, datetime] = {}
    for source in sources:
        try:
            fetched = source.fetch_nodes(ids, force_refresh=force_refresh)
        except DataSourceError as exc:
            failures.append(SourceFailure(source=source.name, message=exc.message, hint=exc.hint))
            _logger.warning("%s data source failed: %s", source.name, exc.message)
            continue
        observations[source.name] = fetched
        if source.last_fetch_skipped:
            skipped[source.name] = source.last_fetch_skipped
        if source.last_fetch_field_coercions:
            field_coercions[source.name] = source.last_fetch_field_coercions
        if source.last_fetch_data_as_of is not None:
            data_as_of[source.name] = source.last_fetch_data_as_of
    return CollectedObservations(
        observations=observations,
        failures=tuple(failures),
        skipped_entries=skipped,
        field_coercions=field_coercions,
        data_as_of=data_as_of,
    )


def _cadence_hints(
    records: Mapping[NodeId, NodeRecord],
    node_ids: Sequence[NodeId],
    options: StatusOptions,
    learned: Mapping[NodeId, timedelta],
) -> dict[NodeId, CadenceHint]:
    """Collect what is known about each node's interval besides its role.

    Args:
        records: Every known node's database record.
        node_ids: The reported nodes.
        options: The override, and the interval of the template or of the
            node's fleet.
        learned: The intervals learned from the health histories.

    Returns:
        One hint per reported node; a configured interval only for a
        template-managed node.
    """
    template = (options.template_interval, options.template_preset)
    return {
        node_id: CadenceHint(
            override=options.expected_interval,
            learned=learned.get(node_id),
            configured=options.fleets.hints_for(records.get(node_id), template)[0],
        )
        for node_id in node_ids
    }


def _configured_presets(
    records: Mapping[NodeId, NodeRecord], node_ids: Sequence[NodeId], options: StatusOptions
) -> dict[NodeId, str]:
    """Collect the modem preset each node's template or fleet gives it, if any."""
    template = (options.template_interval, options.template_preset)
    presets = (
        (node_id, options.fleets.hints_for(records.get(node_id), template)[1])
        for node_id in node_ids
    )
    return {node_id: preset for node_id, preset in presets if preset is not None}


def learned_intervals(
    cache_dir: Path, node_ids: Iterable[NodeId], *, now: float
) -> dict[NodeId, timedelta]:
    """Learn each node's interval from its health history file. Reads only.

    Args:
        cache_dir: The cache directory (the histories are in its
            ``health/``).
        node_ids: The nodes.
        now: The current time, epoch seconds.

    Returns:
        The interval of every node whose history has enough heard hours
        (see :func:`~meshprovision.status.cadence.learned_interval`); a
        missing or unreadable file is no history.
    """
    store = HistoryStore(cache_dir / HISTORY_DIRNAME)
    result: dict[NodeId, timedelta] = {}
    for node_id in node_ids:
        hours = ((bucket.hour, bucket.receptions) for bucket in store.load(node_id).hours)
        interval = learned_interval(hours, now=now)
        if interval is not None:
            result[node_id] = interval
    return result


def build_report(
    *,
    records: Mapping[NodeId, NodeRecord],
    observations_by_source: Mapping[str, Mapping[NodeId, NodeObservation]],
    node_ids: Sequence[NodeId],
    failures: Sequence[SourceFailure] = (),
    now: datetime,
    options: StatusOptions = _DEFAULT_STATUS_OPTIONS,
    learned: Mapping[NodeId, timedelta] | None = None,
) -> StatusReport:
    """Assemble a :class:`StatusReport` from already-collected data. Pure.

    Performs no I/O: every input is already in memory. Cache counters
    (``cache_hits``/``cache_misses``/``network_requests``) are left at
    their defaults here; :func:`run_status` copies them in from the
    :class:`~meshprovision.cache.http.CachedHTTPClient` it drove.

    Args:
        records: Every known node's database record, keyed by id.
        observations_by_source: Per-source observation maps, keyed by
            source name.
        node_ids: The node ids to include in the report, in the desired
            output order (this function never re-sorts it).
        failures: Data sources that failed during collection.
        now: The current time. Must be timezone-aware.
        options: The floors to classify availability against
            (``options.thresholds``), what decides each node's expected
            interval (``options.expected_interval``,
            ``options.template_interval``), the template's preset
            (``options.template_preset``) and what a fleet gives its nodes
            (``options.fleets``); other fields of ``options`` are
            not read here -- they shape what the caller already collected.
        learned: Each node's interval learned from its health history,
            when there is one.

    Returns:
        The assembled, byte-identical-on-identical-input report.

    Raises:
        ValueError: If ``now`` is not timezone-aware.
    """
    merged = merge_all(
        observations_by_source,
        node_ids=node_ids,
        records=records,
        now=now,
        thresholds=options.thresholds,
        cadences=_cadence_hints(records, node_ids, options, learned or {}),
        template_presets=_configured_presets(records, node_ids, options),
    )
    return StatusReport(
        generated_at=now,
        nodes=tuple(replace(node, watch=options.fleets.watch_of(node.record)) for node in merged),
        thresholds=options.thresholds,
        failures=tuple(failures),
    )


def renumber_hints(settings: Settings, ids: Iterable[NodeId], *, now: float) -> tuple[KeyMove, ...]:
    """Read the stored key data for the reported nodes heard on their key-derived id.

    Offline and never raising (see
    :func:`~meshprovision.health.keys.stored_key_moves`): unreadable key
    data gives no hint.

    Args:
        settings: The run's settings.
        ids: The reported nodes.
        now: The current time, epoch seconds.

    Returns:
        The moves of the reported nodes, by old id.
    """
    reported = {node.hex for node in ids}
    return tuple(move for move in stored_key_moves(settings, now=now).moves if move.old in reported)


def run_status(
    settings: Settings,
    options: StatusOptions = _DEFAULT_STATUS_OPTIONS,
    *,
    client: CachedHTTPClient | None = None,
) -> StatusReport:
    """Run one full, read-only status collection and assembly.

    Loads the database (never writing to it), queries the configured
    data sources through a cache-backed HTTP client, and assembles the
    resulting :class:`StatusReport`. ``--watch`` is a CLI concern, not
    this module's: because every request flows through
    :class:`~meshprovision.cache.http.CachedHTTPClient`, calling this
    function again on an interval performs zero network calls as long as
    the calls land inside the cache TTL -- there is no watch loop here.
    Besides the HTTP cache, the only files this writes are the lorastats
    region list and region memo next to it; it also reads (never writes)
    the reported nodes' health history files, unless
    ``options.expected_interval`` is set, to learn how often each is heard.
    With no node to report on (no active node, none asked for), no source
    is queried.

    Args:
        settings: Application settings (database path, cache directory,
            cache TTL, contact string).
        options: Options shaping this run.
        client: An existing HTTP client to reuse instead of constructing
            one. When given, this function does not own it and will not
            close it -- useful for tests and for a CLI ``--watch`` loop
            that wants to reuse one client (and its cache) across polls.

    Returns:
        The assembled status report.

    Raises:
        meshprovision.errors.MissingContactError: If
            ``MESHPROVISION_CONTACT`` is unset and lorastats is one of
            the configured sources.
        meshprovision.errors.SettingsError: If ``options.fleets`` names a
            fleet that is not known.
        meshprovision.errors.SchemaError: If the database cannot be read
            or does not match the expected schema.
        meshprovision.errors.DbValidationError: If any database cell
            fails validation.
        meshprovision.errors.DuplicateNodeError: If a ``node_id`` value
            repeats in the database.
        DbIntegrityError: If loading the database marked the session
            dirty.
    """
    needs_lorastats = SOURCE_LORASTATS in options.sources
    lorastats_contact = settings.require_contact() if needs_lorastats else None
    owned_client = client is None
    active_client = client or CachedHTTPClient(
        cache_dir=settings.require_cache_dir(),
        user_agent=settings.user_agent(require_contact=needs_lorastats),
        ttl=settings.cache_ttl,
        force_refresh=options.force_refresh,
    )
    try:
        records = load_records(settings.db_path)
        # An explicit --node request always wins, even for an archived node
        # (the operator asked for it by name); the default "show everything"
        # case excludes archived nodes -- they were deliberately
        # decommissioned via `mesh db forget` and querying/reporting on them
        # every run would just show a permanently "offline" ghost entry.
        ids = options.fleets.reported(records, options.node_ids)
        archived_count = sum(1 for record in records.values() if record.is_archived)
        # The histories only matter without an override; reading them asks nothing.
        learned = (
            learned_intervals(settings.require_cache_dir(), ids, now=time.time())
            if options.expected_interval is None
            else {}
        )

        sources: list[DataSource] = []
        if SOURCE_LORANET in options.sources:
            sources.append(LoranetSource(active_client))
        if lorastats_contact is not None:
            sources.append(
                LorastatsSource(
                    active_client,
                    contact=lorastats_contact,
                    regions=options.regions,
                    region_list=options.region_list or RegionList(),
                    region_memo=RegionMemo(active_client.cache_dir / REGION_MEMO_FILENAME),
                )
            )

        # A reused client (the --watch loop's) keeps counting across calls;
        # the report carries only this run's share of its totals.
        before = active_client.stats
        # With no node to report on, no answer could change the report: nothing is
        # asked, so a source that is down does not fail an empty database.
        collected = collect_observations(
            sources if ids else (), ids, force_refresh=options.force_refresh
        )
        stats = active_client.stats
        # After collection: every observation predates it, so a node heard
        # while the sources were being fetched never reads as "in the future".
        resolved_now = datetime.now(tz=UTC)
        report = build_report(
            records=records,
            observations_by_source=collected.observations,
            node_ids=ids,
            failures=collected.failures,
            now=resolved_now,
            options=options,
            learned=learned,
        )
        return StatusReport(
            generated_at=report.generated_at,
            nodes=report.nodes,
            thresholds=report.thresholds,
            failures=report.failures,
            skipped_entries=collected.skipped_entries,
            field_coercions=collected.field_coercions,
            data_as_of=collected.data_as_of,
            cache_hits=stats.hits - before.hits,
            cache_misses=stats.misses - before.misses,
            network_requests=stats.network_requests - before.network_requests,
            archived_count=archived_count,
            renumber=renumber_hints(settings, ids, now=time.time()),
            fleets=options.fleets.only,
            observations=tuple(
                found for by_node in collected.observations.values() for found in by_node.values()
            ),
        )
    finally:
        if owned_client:
            active_client.close()

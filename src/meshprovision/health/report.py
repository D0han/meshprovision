"""Read-only health orchestration: status, history refresh, metrics, verdicts.

Like :mod:`meshprovision.status.report` (whose :func:`~meshprovision.status.
report.run_status` it runs first), this module is **strictly read-only**
toward the database and every device: it loads the database and never
saves, replaces, upserts or deletes anything in it
(``tests/unit/test_readonly_status_boundary.py`` walks it for those
operations). Besides what ``mesh status`` writes (the HTTP cache, the
lorastats region list and memo), it writes only the per-node health
history files (:mod:`meshprovision.health.store`). It also reads what
``mesh network`` stored (:func:`~meshprovision.network.maintenance.stored_impacts`),
for how much each node's region relies on it, and sums up the fleet's key
findings (:mod:`meshprovision.health.keys`): for that it may fetch region
raw packets, but only for our regions whose stored key data is more than a
week old (never with ``--no-fetch``), writing the network stores. The key
summary never changes the exit code.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from meshprovision.datasources.lorastats_packets import LorastatsPackets
from meshprovision.datasources.models import epoch_seconds
from meshprovision.errors import ExitCode
from meshprovision.fleet import Watch
from meshprovision.health.drift import (
    ObservedHardware,
    PassiveDrift,
    RecordedIdentity,
    passive_drift,
)
from meshprovision.health.history import NodeHistory
from meshprovision.health.importance import (
    Importance,
    RegionImportance,
    rank_importance,
)
from meshprovision.health.keys import fleet_key_summary
from meshprovision.health.metrics import NodeMetrics, compute_metrics
from meshprovision.health.refresh import HealthRefresher, RefreshFailure, RefreshOutcome
from meshprovision.health.rules import (
    Advice,
    BatteryReading,
    Finding,
    NodeContext,
    Verdict,
    advise,
    assess,
    battery_reading,
)
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.network.maintenance import StoredImpact, stored_impacts
from meshprovision.network.store import NETWORK_DIRNAME
from meshprovision.nodeid import NodeId
from meshprovision.status.cadence import learned_interval
from meshprovision.status.fleets import FleetScope
from meshprovision.status.merge import MergedNode, Thresholds, with_learned_cadence
from meshprovision.status.report import (
    SourceFailure,
    StatusOptions,
    StatusReport,
    build_report,
    load_records,
    run_status,
)
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cache.http import CachedHTTPClient
    from meshprovision.config.settings import Settings
    from meshprovision.datasources.lorastats_regions import RegionList
    from meshprovision.network.keycheck import FleetKeySummary

__all__ = [
    "DEFAULT_DAYS",
    "MAX_DAYS",
    "HealthOptions",
    "HealthReport",
    "NodeHealth",
    "StatusHealth",
    "assess_nodes",
    "assess_status",
    "current_battery",
    "refresh_status_histories",
    "region_importance",
    "rejudged_nodes",
    "run_health",
]

DEFAULT_DAYS: Final[int] = 7
"""The default window of ``mesh health``, in days."""

MAX_DAYS: Final[int] = 30
"""The longest window: the history keeps 30 days."""


@dataclass(frozen=True, slots=True)
class HealthOptions:
    """Everything that shapes one ``mesh health`` run.

    Attributes:
        days: The window, in days (1 to :data:`MAX_DAYS`).
        fetch: Whether to ask any source; ``False`` reads only the history.
        refresh: Refresh even within the 10-minute interval (still at
            most once a minute per node).
        gateway_checks: Also check what each node uplinked as a gateway.
        node_ids: Which nodes to report on; empty means every active one.
        regions: The lorastats regions (as for ``mesh status``).
        region_list: Where the regions come from when none are given.
        force_refresh: Bypass the HTTP cache for ``mesh status``'s requests.
        expected_interval: Every reported node's expected interval
            (``--expected-interval``), as for ``mesh status``.
        template_interval: The template's node-info interval, for the
            template-managed nodes.
        template_preset: The template's modem preset, for the
            template-managed nodes no source reports one for.
        fleets: Which fleets to report on, and each one's own interval,
            preset and ``watch`` level, as for ``mesh status``.
    """

    days: int = DEFAULT_DAYS
    fetch: bool = True
    refresh: bool = False
    gateway_checks: bool = False
    node_ids: tuple[NodeId, ...] = ()
    regions: tuple[str, ...] = ()
    region_list: RegionList | None = None
    force_refresh: bool = False
    expected_interval: timedelta | None = None
    template_interval: timedelta | None = None
    template_preset: str | None = None
    fleets: FleetScope = field(default_factory=FleetScope)


@dataclass(frozen=True, slots=True)
class NodeHealth:
    """One node's health.

    Attributes:
        node: Its ``mesh status`` view (names, role, last seen, battery),
            re-judged with the interval its history gives.
        metrics: Its metrics over the window.
        verdict: Its verdict.
        findings: The reasons for it.
        importance: How much our other nodes rely on it.
        advice: Configuration changes worth considering.
        role: Its role, from the sources, its node info or the database.
        history_fetched_at: When its history was last refreshed.
        drift: How its database row differs from what was heard of it (see
            :mod:`meshprovision.health.drift`); never part of the verdict.
    """

    node: MergedNode
    metrics: NodeMetrics
    verdict: Verdict
    findings: tuple[Finding, ...]
    importance: Importance
    advice: tuple[Advice, ...]
    role: str | None
    history_fetched_at: float | None
    drift: tuple[PassiveDrift, ...] = ()


@dataclass(frozen=True, slots=True)
class HealthReport:
    """The result of one ``mesh health`` run.

    Attributes:
        generated_at: When it was assembled (timezone-aware).
        days: The window, in days.
        fetched: Whether any source was asked.
        nodes: Every reported node's health, in database order.
        status: The ``mesh status`` report behind it (``None`` without fetching).
        refresh: What the history refresh did (``None`` without fetching).
        network_requests: Network requests made by the whole run.
        keys: The fleet's key findings (``None`` when they could not be
            summed up); never part of the exit code.
        key_notes: Notes about the key data (stale, not refreshed, skipped).
        command_options: The global ``mesh`` options the renumber hints'
            commands repeat (see :class:`~meshprovision.status.report.StatusReport`).
    """

    generated_at: datetime
    days: int
    fetched: bool
    nodes: tuple[NodeHealth, ...]
    status: StatusReport | None = None
    refresh: RefreshOutcome | None = None
    network_requests: int = 0
    keys: FleetKeySummary | None = None
    key_notes: tuple[str, ...] = ()
    command_options: str = ""

    @property
    def source_failures(self) -> tuple[SourceFailure, ...]:
        """The ``mesh status`` sources that failed."""
        return () if self.status is None else self.status.failures

    @property
    def refresh_failures(self) -> tuple[RefreshFailure, ...]:
        """The nodes whose history refresh failed."""
        return () if self.refresh is None else self.refresh.failures

    def exit_code(self) -> int:
        """The exit code: :attr:`ExitCode.STATUS_DEGRADED` on a critical or unseen node or failure.

        Returns:
            7 when any node's verdict is critical, any source or refresh
            failed or, when the sources were asked, a database node's (not
            archived) verdict is unknown (no history heard it and no source
            gives a last-seen time for it), else 0. A quiet node's verdict
            does not count; its failed refresh does. Drift from the database
            (:attr:`NodeHealth.drift`) and key findings (:attr:`keys`) never
            change it.
        """
        counted = [node for node in self.nodes if node.node.watch is not Watch.QUIET]
        critical = any(node.verdict is Verdict.CRIT for node in counted)
        unseen = self.fetched and any(
            node.verdict is Verdict.UNKNOWN and node.node.in_active_database for node in counted
        )
        if critical or unseen or self.source_failures or self.refresh_failures:
            return int(ExitCode.STATUS_DEGRADED)
        return int(ExitCode.OK)


def _role(node: MergedNode, history: NodeHistory) -> str | None:
    """Pick a node's role: the sources', else its node info's, else the database's.

    The role is printed in the detail report and in finding texts, so it
    is escaped here whichever origin wins (a newline would add lines).
    """
    if node.role:
        role = node.role
    elif history.nodeinfo is not None and history.nodeinfo.role:
        role = history.nodeinfo.role
    elif node.record is not None and node.record.role:
        role = node.record.role
    else:
        return None
    return terminal_safe(role)


def _context(node: MergedNode, role: str | None) -> NodeContext:
    """Gather what the rules know about a node beyond its history."""
    return NodeContext(
        role=role,
        last_seen=epoch_seconds(node.last_seen),
        battery=node.battery_level,
        battery_time=epoch_seconds(node.last_device_metrics),
        stale_after=node.thresholds.stale_after.total_seconds(),
        offline_after=node.thresholds.offline_after.total_seconds(),
        expected_interval=node.cadence.interval.total_seconds(),
        cadence_source=node.cadence.source.value,
        preset=node.modem_preset,
        online_local_nodes=node.online_local_nodes,
        watch=node.watch,
    )


def _recorded_identity(node: MergedNode) -> RecordedIdentity | None:
    """What a node's row claims, for an active template-managed row a device run filled."""
    record = node.record
    if record is None or not node.in_active_database or node.management != "template":
        return None
    # A website may have filled the version of a row that no device run ever updated.
    if not record.firmware_version or record.last_updated_ts is None:
        return None
    return RecordedIdentity(
        short_name=record.short_name,
        long_name=record.long_name,
        role=record.role,
        hw_model=record.hw_model,
        updated_at=epoch_seconds(record.last_updated_ts),
    )


def _observed_hardware(node: MergedNode) -> ObservedHardware | None:
    """The hardware model the sources report, with when the source that reported it saw the node."""
    if node.hw_model is None or node.hw_model_seen is None:
        return None
    return ObservedHardware(node.hw_model, node.hw_model_seen.timestamp())


def current_battery(health: NodeHealth) -> BatteryReading | None:
    """Return the battery reading ``health``'s battery rule judged (see :func:`battery_reading`).

    Args:
        health: The node's health.

    Returns:
        Its newest battery reading from its history or ``mesh status``, or
        ``None``.
    """
    return battery_reading(health.metrics, _context(health.node, health.role))


def assess_nodes(
    nodes: Sequence[MergedNode],
    histories: Mapping[NodeId, NodeHistory],
    *,
    fleet: Sequence[NodeId],
    now: float,
    days: int,
    floor: Thresholds | None = None,
    region: Mapping[NodeId, RegionImportance] = MappingProxyType({}),
    quiet: Collection[NodeId] = frozenset(),
) -> tuple[NodeHealth, ...]:
    """Judge each reported node's health from its history. Pure.

    Each node is first re-judged with the interval its history gives
    (:func:`~meshprovision.status.merge.with_learned_cadence`), so a
    history refreshed after ``mesh status``'s collection already counts.

    Args:
        nodes: The reported nodes' ``mesh status`` views, in output order.
        histories: Every fleet node's history (a missing one is empty).
        fleet: Our nodes: their histories decide importance and which
            relay bytes can be attributed.
        now: The window's end, epoch seconds.
        days: The window, in days.
        floor: The shortest thresholds the nodes were merged with
            (``None``: the defaults).
        region: How much each node's region relied on it (see
            :func:`~meshprovision.health.importance.rank_importance`).
        quiet: The nodes of ``fleet`` watched as quiet, which count in no
            other node's importance.

    Returns:
        One :class:`NodeHealth` per reported node, in ``nodes`` order.
    """
    floors = floor if floor is not None else Thresholds()
    everyone = tuple(dict.fromkeys((*fleet, *(node.node_id for node in nodes))))

    def history_of(node_id: NodeId) -> NodeHistory:
        return histories.get(node_id) or NodeHistory(node=node_id)

    metrics = {
        node_id: compute_metrics(history_of(node_id), now=now, days=days, fleet=everyone)
        for node_id in everyone
    }
    roles = {node.node_id: _role(node, history_of(node.node_id)) for node in nodes}
    importance = rank_importance(metrics, roles, region=region, quiet=quiet)
    result = []
    for merged in nodes:
        node = _rejudged(merged, history_of(merged.node_id), now=now, floor=floors)
        role = roles[node.node_id]
        context = _context(node, role)
        verdict, findings = assess(metrics[node.node_id], context)
        result.append(
            NodeHealth(
                node=node,
                metrics=metrics[node.node_id],
                verdict=verdict,
                findings=findings,
                importance=importance[node.node_id],
                advice=advise(metrics[node.node_id], context, importance[node.node_id]),
                role=role,
                history_fetched_at=history_of(node.node_id).fetched_at,
                drift=passive_drift(
                    _recorded_identity(node),
                    history_of(node.node_id).nodeinfo,
                    _observed_hardware(node),
                    now=now,
                ),
            )
        )
    return tuple(result)


def _rejudged(
    node: MergedNode, history: NodeHistory, *, now: float, floor: Thresholds
) -> MergedNode:
    """Re-judge ``node`` with the interval ``history`` gives (see ``with_learned_cadence``)."""
    hours = ((bucket.hour, bucket.receptions) for bucket in history.hours)
    return with_learned_cadence(node, learned_interval(hours, now=now), floor)


def rejudged_nodes(
    nodes: Sequence[MergedNode],
    histories: Mapping[NodeId, NodeHistory],
    *,
    now: float,
    floor: Thresholds,
) -> tuple[MergedNode, ...]:
    """Re-judge a ``mesh status`` report's nodes with the histories a refresh gave.

    ``mesh status`` learns each node's interval before its refresh; this
    makes the refreshed histories count for the same run (its table, JSON
    and exit code), as :func:`assess_nodes` does for the health columns.

    Args:
        nodes: The report's nodes.
        histories: Their histories after the refresh (a missing one leaves
            its node as it is).
        now: The current time, epoch seconds.
        floor: The report's thresholds (the floors).

    Returns:
        The nodes, in order, each re-judged (an override stays).
    """
    return tuple(
        _rejudged(node, histories[node.node_id], now=now, floor=floor)
        if node.node_id in histories
        else node
        for node in nodes
    )


def _refresh(
    refresher: HealthRefresher, nodes: Sequence[MergedNode], *, gateway_check: bool
) -> RefreshOutcome:
    """Refresh the histories of ``nodes``, in the region lorastats found each in."""
    return refresher.refresh(
        [(node.node_id, node.lorastats_region) for node in nodes],
        boots={
            node.node_id: node.last_boot.timestamp() for node in nodes if node.last_boot is not None
        },
        gateway_check=gateway_check,
    )


@dataclass(frozen=True, slots=True)
class StatusHealth:
    """The health columns of ``mesh status --detail full``.

    Attributes:
        days: The window, in days.
        nodes: Each reported node's health.
        refresh: What the history refresh did.
        network_requests: Network requests the refresh made.
    """

    days: int
    nodes: Mapping[NodeId, NodeHealth]
    refresh: RefreshOutcome
    network_requests: int


def refresh_status_histories(report: StatusReport, refresher: HealthRefresher) -> RefreshOutcome:
    """Refresh the stale histories of a ``mesh status`` report's nodes.

    Costs what :mod:`meshprovision.health.refresh` documents per due node
    (the refresher decides which are due), never a gateway check.

    Args:
        report: The status report.
        refresher: The refresher (one per process, shared by ``--watch`` polls).

    Returns:
        What the refresh did.
    """
    return _refresh(refresher, report.nodes, gateway_check=False)


def assess_status(
    report: StatusReport,
    refresher: HealthRefresher,
    *,
    client: CachedHTTPClient,
    days: int = DEFAULT_DAYS,
    clock: Callable[[], float] = time.time,
) -> StatusHealth:
    """Refresh and judge the nodes of a ``mesh status`` report (``--detail full``).

    The reported nodes are the fleet. Costs what
    :mod:`meshprovision.health.refresh` documents per due node, never a
    gateway check.

    Args:
        report: The status report.
        refresher: The refresher (one per process, shared by ``--watch`` polls).
        client: The HTTP client the refresher uses, to count its requests.
        days: The window, in days.
        clock: Callable returning the current unix epoch seconds, the one
            the refresher and its store run on.

    Returns:
        The health of every reported node.
    """
    before = client.stats.network_requests
    outcome = _refresh(refresher, report.nodes, gateway_check=False)
    fleet = tuple(node.node_id for node in report.nodes)
    healths = assess_nodes(
        report.nodes,
        outcome.histories,
        fleet=fleet,
        now=clock(),
        days=days,
        floor=report.thresholds,
        quiet=frozenset(node.node_id for node in report.nodes if node.watch is Watch.QUIET),
    )
    return StatusHealth(
        days=days,
        nodes={health.node.node_id: health for health in healths},
        refresh=outcome,
        network_requests=client.stats.network_requests - before,
    )


def region_importance(stored: StoredImpact) -> RegionImportance:
    """Map a stored region impact to what the pure rules know of it.

    Args:
        stored: A node's impact in its best stored region.

    Returns:
        The counts and level the rules and the renderer use.
    """
    impact = stored.impact
    return RegionImportance(
        region=stored.region,
        as_of=stored.fetched_at,
        level=impact.level.value,
        carried_share=impact.carried_share,
        sole_first_hop_for=len(impact.sole_first_hop_for),
        origins_relying=len(impact.origins),
        gateways_relying=len(impact.gateways),
        only_gateway_for=len(impact.only_gateway_for),
        uncredited_byte=impact.uncredited_byte,
    )


def _region_importances(
    settings: Settings, nodes: Sequence[MergedNode], *, now: float
) -> dict[NodeId, RegionImportance]:
    """Read how much each reported node's region relied on it, from the store only."""
    stored = stored_impacts(
        (node.node_id for node in nodes), settings.require_cache_dir() / NETWORK_DIRNAME, now=now
    )
    return {node: region_importance(impact) for node, impact in stored.items()}


def run_health(
    settings: Settings,
    options: HealthOptions,
    *,
    client: CachedHTTPClient,
    refresher: HealthRefresher | None = None,
) -> HealthReport:
    """Run one ``mesh health``: status, history refresh, assessment.

    With ``options.fetch``, runs ``mesh status``'s collection for the
    reported nodes (its own request budget), then refreshes the history of
    every reported node lorastats found (see
    :mod:`meshprovision.health.refresh` for that budget). Without, or with
    no node to report on (no active node, none asked for), it asks nothing
    and reads only the database and the histories.

    Args:
        settings: Application settings (database path, cache directory).
        options: Options shaping this run.
        client: The HTTP client; this function does not close it.
        refresher: The refresher to use (one keeps its refresh times for
            the process); ``None`` builds one.

    Returns:
        The assembled report.

    Each reported node's importance also counts how much its region relied
    on it, from what ``mesh network`` stored (never fetched here; nothing
    when the store has no recent data).

    Raises:
        meshprovision.errors.MissingContactError: If fetching and
            ``MESHPROVISION_CONTACT`` is unset.
        meshprovision.errors.SettingsError: If ``options.fleets`` names a
            fleet that is not known.
        meshprovision.errors.DbError: If the database cannot be loaded.
    """
    records = load_records(settings.db_path)
    active = tuple(node_id for node_id, record in records.items() if not record.is_archived)
    ids = options.fleets.reported(records, options.node_ids)
    fetch = options.fetch and bool(ids)
    store = HistoryStore(settings.require_cache_dir() / HISTORY_DIRNAME)
    before = client.stats.network_requests
    status: StatusReport | None = None
    outcome: RefreshOutcome | None = None
    status_options = StatusOptions(
        force_refresh=options.force_refresh,
        regions=options.regions,
        node_ids=ids,
        region_list=options.region_list,
        expected_interval=options.expected_interval,
        template_interval=options.template_interval,
        template_preset=options.template_preset,
        fleets=options.fleets,
    )
    if fetch:
        status = run_status(settings, status_options, client=client)
        nodes = status.nodes
        active_refresher = refresher or HealthRefresher(
            store, LorastatsPackets(client), force=options.refresh
        )
        outcome = _refresh(active_refresher, nodes, gateway_check=options.gateway_checks)
        refreshed: Mapping[NodeId, NodeHistory] = outcome.histories
    else:
        nodes = build_report(
            records=records,
            observations_by_source={},
            node_ids=ids,
            now=datetime.now(tz=UTC),
            options=status_options,
        ).nodes
        refreshed = {}
    fleet = tuple(dict.fromkeys((*active, *ids)))
    histories = {
        node_id: refreshed[node_id] if node_id in refreshed else store.load(node_id)
        for node_id in fleet
    }
    keys, key_notes = fleet_key_summary(
        settings, active=active, fetch=fetch, client=client, now=time.time()
    )
    generated_at = datetime.now(tz=UTC)
    now = generated_at.timestamp()
    return HealthReport(
        generated_at=generated_at,
        days=options.days,
        fetched=fetch,
        nodes=assess_nodes(
            nodes,
            histories,
            fleet=fleet,
            now=now,
            days=options.days,
            region=_region_importances(settings, nodes, now=now),
            quiet=frozenset(
                node_id
                for node_id in fleet
                if options.fleets.watch_of(records.get(node_id)) is Watch.QUIET
            ),
        ),
        status=status,
        refresh=outcome,
        network_requests=client.stats.network_requests - before,
        keys=keys,
        key_notes=key_notes,
    )

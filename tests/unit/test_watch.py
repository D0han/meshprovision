"""``watch``: which nodes decide the exit codes of ``mesh status`` and ``mesh health``."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from types import MappingProxyType

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.fleet import Watch
from meshprovision.health.history import HOUR_SECONDS, HourBucket, NodeHistory
from meshprovision.health.importance import MIN_RECEPTIONS, rank_importance
from meshprovision.health.metrics import BatteryTrend, NodeMetrics, RelayShare
from meshprovision.health.report import HealthReport, NodeHealth, assess_nodes
from meshprovision.health.rules import NodeContext, Verdict, assess
from meshprovision.nodeid import NodeId
from meshprovision.status.fleets import FleetScope
from meshprovision.status.merge import Availability, MergedNode, Thresholds, with_learned_cadence
from meshprovision.status.report import (
    SourceFailure,
    StatusOptions,
    StatusReport,
    build_report,
)

pytestmark = pytest.mark.unit

_A = NodeId.from_hex("deadbe01")
_B = NodeId.from_hex("deadbe02")
_C = NodeId.from_hex("deadbe03")
_NOW = datetime(2026, 12, 20, 20, 0, tzinfo=UTC)
_EPOCH = _NOW.timestamp()
_ARCHIVED = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)


# --- which level applies --------------------------------------------------------------


@pytest.mark.parametrize(
    ("cell", "fleet", "expected"),
    [
        ("", "", Watch.NORMAL),
        ("critical", "", Watch.CRITICAL),
        ("", "friends", Watch.QUIET),
        ("normal", "friends", Watch.NORMAL),
        ("critical", "friends", Watch.CRITICAL),
        ("", "undefined", Watch.NORMAL),
        ("paged", "friends", Watch.QUIET),
        ("paged", "", Watch.NORMAL),
    ],
)
def test_the_rows_own_cell_wins_over_its_fleets_default(
    cell: str, fleet: str, expected: Watch
) -> None:
    scope = FleetScope(watch={"friends": Watch.QUIET})

    assert scope.watch_of(NodeRecord(node_id=_A.hex, fleet=fleet, watch=cell)) is expected


def test_a_node_without_a_row_is_watched_as_normal() -> None:
    assert FleetScope(watch={"": Watch.QUIET}).watch_of(None) is Watch.NORMAL


def test_a_report_carries_each_nodes_level_through_a_learned_interval() -> None:
    rows = (
        NodeRecord(node_id=_A.hex, fleet="hilltops"),
        NodeRecord(node_id=_B.hex, watch="quiet"),
        NodeRecord(node_id=_C.hex),
    )
    nodes = build_report(
        records={row.node: row for row in rows},
        observations_by_source={},
        node_ids=[row.node for row in rows],
        now=_NOW,
        options=StatusOptions(fleets=FleetScope(watch={"hilltops": Watch.CRITICAL})),
    ).nodes

    assert [node.watch for node in nodes] == [Watch.CRITICAL, Watch.QUIET, Watch.NORMAL]
    learned = with_learned_cadence(nodes[0], timedelta(hours=6), Thresholds())
    assert learned.watch is Watch.CRITICAL


# --- mesh status ------------------------------------------------------------------------


def _status(watch: Watch, availability: Availability, *, row: bool = True) -> StatusReport:
    record = NodeRecord(node_id=_A.hex) if row else None
    node = MergedNode(node_id=_A, record=record, watch=watch, availability=availability)
    return StatusReport(generated_at=_NOW, nodes=(node,), thresholds=Thresholds())


@pytest.mark.parametrize(
    ("watch", "failing"),
    [
        (
            Watch.CRITICAL,
            {Availability.STALE, Availability.OFFLINE, Availability.UNKNOWN},
        ),
        (Watch.NORMAL, {Availability.OFFLINE, Availability.UNKNOWN}),
        (Watch.QUIET, set()),
    ],
)
def test_the_status_exit_code_table(watch: Watch, failing: set[Availability]) -> None:
    for availability in Availability:
        report = _status(watch, availability)

        assert report.exit_code() == (7 if availability in failing else 0), availability
        assert report.exit_code(fail_on_offline=False) == 0


def test_an_unseen_node_without_an_active_row_still_does_not_count() -> None:
    report = _status(Watch.CRITICAL, Availability.UNKNOWN)
    archived = dataclasses.replace(
        report.nodes[0], record=NodeRecord(node_id=_A.hex, archived_at=_ARCHIVED)
    )

    assert _status(Watch.NORMAL, Availability.UNKNOWN, row=False).exit_code() == 0
    assert dataclasses.replace(report, nodes=(archived,)).exit_code() == 0


def test_a_quiet_node_does_not_hide_another_ones_alarm_or_a_failure() -> None:
    quiet = _status(Watch.QUIET, Availability.OFFLINE)
    other = MergedNode(node_id=_B, availability=Availability.OFFLINE)

    assert dataclasses.replace(quiet, nodes=(*quiet.nodes, other)).exit_code() == 7
    assert dataclasses.replace(quiet, failures=(SourceFailure("loranet", "down"),)).exit_code() == 7
    assert dataclasses.replace(quiet, skipped_entries={"loranet": 1}).exit_code() == 7
    assert dataclasses.replace(quiet, field_coercions={"loranet": 1}).exit_code() == 7


def test_the_summary_names_the_stale_critical_nodes_and_counts_the_quiet_ones() -> None:
    critical = _status(Watch.CRITICAL, Availability.STALE)
    normal = _status(Watch.NORMAL, Availability.STALE)
    quiet = _status(Watch.QUIET, Availability.UNKNOWN)

    assert "; 1 stale critical node(s)" in critical.summary()
    assert "critical" not in normal.summary()
    assert "1 unknown; 1 database node(s) without a last-seen time" in quiet.summary()
    assert "critical" not in _status(Watch.CRITICAL, Availability.OFFLINE).summary()


# --- the health rules ---------------------------------------------------------------------


def _metrics(**fields: object) -> NodeMetrics:
    base: dict[str, object] = {
        "node": _A,
        "days": 7,
        "window_start": _EPOCH - 7 * 86400,
        "now": _EPOCH,
        "covered_hours": 24,
        "last_heard": _EPOCH - 60,
    }
    return NodeMetrics(**(base | fields))  # type: ignore[arg-type]


def _battery(level: int, slope: float | None = None) -> BatteryTrend:
    return BatteryTrend(
        latest=level, latest_time=_EPOCH - 60, points=8, span_hours=20.0, slope_per_day=slope
    )


_RAISED = {
    "silent": _metrics(last_heard=_EPOCH - 3 * 3600),
    "silent_hours": _metrics(longest_silence_hours=10),
    "battery_low": _metrics(battery=_battery(15)),
    "reboots": _metrics(boots=(_EPOCH - 3000, _EPOCH - 2000, _EPOCH - 1000)),
    "single_gateway": _metrics(
        receptions=MIN_RECEPTIONS, gateways=((_B.hex, MIN_RECEPTIONS),), gateway_count=1
    ),
    "never_heard": _metrics(last_heard=None, covered_hours=10),
}
_KEPT = {
    "battery_draining": _metrics(battery=_battery(80, -15.0)),
    "channel_busy": _metrics(channel_utilization=30.0),
    "airtime_high": _metrics(air_util_tx=6.0),
}


@pytest.mark.parametrize("code", [*_RAISED, *_KEPT])
def test_which_warnings_a_critical_node_turns_critical(code: str) -> None:
    metrics = (_RAISED | _KEPT)[code]
    raised = Verdict.CRIT if code in _RAISED else Verdict.WARN

    found = {
        watch: [(finding.code, finding.severity) for finding in assess(metrics, context)[1]]
        for watch in Watch
        for context in [NodeContext(watch=watch)]
    }

    assert found == {
        Watch.CRITICAL: [(code, raised)],
        Watch.NORMAL: [(code, Verdict.WARN)],
        Watch.QUIET: [(code, Verdict.WARN)],
    }
    assert assess(metrics, NodeContext(watch=Watch.CRITICAL))[0] is raised


def test_a_raised_finding_comes_first_and_keeps_its_text() -> None:
    metrics = _metrics(channel_utilization=30.0, longest_silence_hours=10)

    verdict, findings = assess(metrics, NodeContext(watch=Watch.CRITICAL))
    _, normal = assess(metrics, NodeContext())

    assert verdict is Verdict.CRIT
    assert [finding.code for finding in findings] == ["silent_hours", "channel_busy"]
    assert {finding.text for finding in findings} == {finding.text for finding in normal}


def test_a_critical_node_without_findings_or_data_is_judged_as_any_other() -> None:
    context = NodeContext(watch=Watch.CRITICAL)

    assert assess(_metrics(), context) == (Verdict.OK, ())
    assert assess(_metrics(last_heard=None, covered_hours=0), context)[0] is Verdict.UNKNOWN


# --- importance -----------------------------------------------------------------------------


def test_quiet_nodes_do_not_count_in_the_importance_of_others() -> None:
    relay = RelayShare(byte=0x01, receptions=MIN_RECEPTIONS, share=0.9, candidates=(_A,))
    dependent = {
        "receptions": MIN_RECEPTIONS,
        "gateways": ((_A.hex, MIN_RECEPTIONS),),
        "relayed": MIN_RECEPTIONS,
        "relays": (relay,),
    }
    fleet = {
        _A: _metrics(),
        _B: _metrics(node=_B, **dependent),
        _C: _metrics(node=_C, **dependent),
    }

    everyone = rank_importance(fleet, {})[_A]
    without_b = rank_importance(fleet, {}, quiet={_B})[_A]
    nobody = rank_importance(fleet, {}, quiet={_B, _C})[_A]

    assert (everyone.uplinked, everyone.sole_gateway_for) == ((_B, _C), (_B, _C))
    assert everyone.dependents == (_B, _C)
    assert (without_b.uplinked, without_b.sole_gateway_for) == ((_C,), (_C,))
    assert without_b.dependents == (_C,)
    assert (nobody.score, nobody.reasons) == (0, ())


def test_a_quiet_node_has_an_importance_of_its_own() -> None:
    fleet = {
        _A: _metrics(),
        _B: _metrics(node=_B, receptions=MIN_RECEPTIONS, gateways=((_A.hex, MIN_RECEPTIONS),)),
    }

    assert rank_importance(fleet, {}, quiet={_A})[_A].sole_gateway_for == (_B,)


# --- mesh health ------------------------------------------------------------------------------


def _health(watch: Watch, verdict: Verdict) -> NodeHealth:
    node = MergedNode(node_id=_A, record=NodeRecord(node_id=_A.hex), watch=watch)
    (health,) = assess_nodes([node], {}, fleet=(), now=_EPOCH, days=7)
    return dataclasses.replace(health, verdict=verdict)


@pytest.mark.parametrize(
    ("watch", "failing"),
    [
        (Watch.CRITICAL, {Verdict.CRIT, Verdict.UNKNOWN}),
        (Watch.NORMAL, {Verdict.CRIT, Verdict.UNKNOWN}),
        (Watch.QUIET, set()),
    ],
)
def test_the_health_exit_code_table(watch: Watch, failing: set[Verdict]) -> None:
    for verdict in Verdict:
        report = HealthReport(
            generated_at=_NOW, days=7, fetched=True, nodes=(_health(watch, verdict),)
        )
        assert report.exit_code() == (7 if verdict in failing else 0), verdict


def test_a_quiet_node_does_not_hide_a_source_failure_or_another_node() -> None:
    quiet = _health(Watch.QUIET, Verdict.CRIT)
    report = HealthReport(generated_at=_NOW, days=7, fetched=True, nodes=(quiet,))
    failed = StatusReport(
        generated_at=_NOW,
        nodes=(),
        thresholds=Thresholds(),
        failures=(SourceFailure("loranet", "down"),),
    )

    assert dataclasses.replace(report, status=failed).exit_code() == 7
    both = (quiet, _health(Watch.NORMAL, Verdict.CRIT))
    assert dataclasses.replace(report, nodes=both).exit_code() == 7


def test_assessing_nodes_uses_each_ones_level_and_the_fleets_quiet_ones() -> None:
    hour = int(_EPOCH) - HOUR_SECONDS
    heard = HourBucket(hour, receptions=30, gateways=MappingProxyType({_A.hex: 30}))
    seen = _NOW - timedelta(minutes=5)
    node = MergedNode(
        node_id=_A,
        watch=Watch.CRITICAL,
        last_seen=seen,
        battery_level=15,
        last_device_metrics=seen,
    )
    histories = {_B: NodeHistory(node=_B, hours=(heard,))}

    def importance_with(quiet: set[NodeId]) -> tuple[NodeId, ...]:
        (health,) = assess_nodes([node], histories, fleet=(_A, _B), now=_EPOCH, days=7, quiet=quiet)
        assert health.verdict is Verdict.CRIT
        return health.importance.uplinked

    assert importance_with(set()) == (_B,)
    assert importance_with({_B}) == ()


def test_a_critical_node_never_heard_in_too_few_hours_stays_unknown() -> None:
    metrics = _metrics(last_heard=None, covered_hours=1)

    verdict, findings = assess(metrics, NodeContext(watch=Watch.CRITICAL))

    assert [(f.code, f.severity) for f in findings] == [("never_heard", Verdict.UNKNOWN)]
    assert verdict is Verdict.UNKNOWN

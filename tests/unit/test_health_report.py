"""Assembling node health from status views and histories; the health exit code."""

from __future__ import annotations

import dataclasses
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from typing import cast

import httpx
import pytest
import respx

from meshprovision.cache.http import CachedHTTPClient
from meshprovision.config.settings import Settings
from meshprovision.datasources.base import SOURCE_LORANET, SOURCE_LORASTATS
from meshprovision.datasources.models import NodeObservation
from meshprovision.db import ods_write
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import ManagementMode
from meshprovision.errors import ExitCode
from meshprovision.health import report as health_report_module
from meshprovision.health.history import HOUR_SECONDS, HourBucket, NodeHistory, NodeInfoSeen
from meshprovision.health.importance import (
    RegionImportance,
)
from meshprovision.health.refresh import RefreshFailure, RefreshOutcome
from meshprovision.health.report import (
    HealthOptions,
    HealthReport,
    NodeHealth,
    assess_nodes,
    assess_status,
    refresh_status_histories,
    region_importance,
    rejudged_nodes,
    run_health,
)
from meshprovision.health.rules import (
    Verdict,
)
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.network.impact import Dependant, Level, NodeImpact
from meshprovision.network.keycheck import FleetKeySummary
from meshprovision.network.maintenance import StoredImpact
from meshprovision.network.resolve import Confidence, Resolution
from meshprovision.nodeid import NodeId
from meshprovision.status.cadence import Cadence, CadenceSource
from meshprovision.status.merge import Availability, MergedNode, Thresholds, merge_observations
from meshprovision.status.report import SourceFailure, StatusReport

pytestmark = pytest.mark.unit

_A = NodeId.from_hex("ab1a2b57")
_B = NodeId.from_hex("979ed146")
_NOW = datetime(2026, 10, 20, 20, 0, tzinfo=UTC)
_H = int(_NOW.timestamp()) - HOUR_SECONDS


def _history(node: NodeId, **fields: object) -> NodeHistory:
    return NodeHistory(node=node, **fields)  # type: ignore[arg-type]


def _assess(nodes, histories, fleet=()) -> tuple[NodeHealth, ...]:
    return assess_nodes(nodes, histories, fleet=fleet, now=_NOW.timestamp(), days=7)


def test_the_role_comes_from_the_sources_then_the_node_info_then_the_database() -> None:
    record = NodeRecord(node_id=_A.hex, short_name="A", long_name="Alpha", role="CLIENT")
    info = NodeInfoSeen(_NOW.timestamp(), "A", "Alpha", "ROUTER_LATE")
    with_info = {_A: _history(_A, nodeinfo=info)}

    sources = _assess([MergedNode(node_id=_A, role="REPEATER", record=record)], with_info)
    nodeinfo = _assess([MergedNode(node_id=_A, record=record)], with_info)
    database = _assess([MergedNode(node_id=_A, record=record)], {})
    nothing = _assess([MergedNode(node_id=_A)], {})

    assert [h[0].role for h in (sources, nodeinfo, database, nothing)] == [
        "REPEATER",
        "ROUTER_LATE",
        "CLIENT",
        None,
    ]


def test_a_node_without_history_and_without_a_sighting_is_unknown() -> None:
    (health,) = _assess([MergedNode(node_id=_A)], {})

    assert health.verdict is Verdict.UNKNOWN
    assert health.metrics.covered_hours == 0
    assert health.history_fetched_at is None


def test_the_status_view_feeds_the_rules() -> None:
    seen = _NOW.replace(hour=19, minute=50)
    node = MergedNode(node_id=_A, last_seen=seen, battery_level=5, last_device_metrics=seen)

    (health,) = _assess([node], {_A: _history(_A, fetched_at=123.0)})

    assert health.verdict is Verdict.CRIT
    assert [f.code for f in health.findings] == ["battery_low"]
    assert health.history_fetched_at == 123.0


def test_importance_counts_fleet_nodes_that_are_not_reported() -> None:
    sole = HourBucket(_H, receptions=30, gateways=MappingProxyType({_A.hex: 30}))
    histories = {_A: _history(_A), _B: _history(_B, hours=(sole,))}

    (health,) = _assess([MergedNode(node_id=_A)], histories, fleet=(_A, _B))

    assert health.importance.sole_gateway_for == (_B,)
    assert health.importance.uplinked == (_B,)


def test_relay_bytes_are_attributed_to_reported_nodes_outside_the_fleet() -> None:
    relayed = HourBucket(_H, receptions=30, relays=MappingProxyType({0x46: 30}))

    (health,) = _assess([MergedNode(node_id=_A)], {_A: _history(_A, hours=(relayed,))}, fleet=(_B,))

    assert health.metrics.relays[0].candidates == (_B,)
    unknown = _assess([MergedNode(node_id=_A)], {_A: _history(_A, hours=(relayed,))})
    assert unknown[0].metrics.relays[0].candidates == ()


def _report(*verdicts: Verdict, status: StatusReport | None = None, refresh=None) -> HealthReport:
    nodes = []
    for verdict in verdicts:
        (health,) = _assess([MergedNode(node_id=_A)], {})
        nodes.append(
            NodeHealth(
                node=health.node,
                metrics=health.metrics,
                verdict=verdict,
                findings=(),
                importance=health.importance,
                advice=(),
                role=None,
                history_fetched_at=None,
            )
        )
    return HealthReport(
        generated_at=_NOW, days=7, fetched=True, nodes=tuple(nodes), status=status, refresh=refresh
    )


def _status(*failures: SourceFailure) -> StatusReport:
    return StatusReport(generated_at=_NOW, nodes=(), thresholds=Thresholds(), failures=failures)


def test_the_exit_code_is_degraded_only_for_a_critical_node_or_a_failure() -> None:
    degraded = int(ExitCode.STATUS_DEGRADED)

    assert _report(Verdict.OK, Verdict.WARN, Verdict.UNKNOWN).exit_code() == 0
    assert _report(Verdict.OK, Verdict.CRIT).exit_code() == degraded
    assert _report(status=_status(SourceFailure("loranet", "down"))).exit_code() == degraded
    assert _report(status=_status()).exit_code() == 0
    failed = RefreshOutcome(histories={}, failures=(RefreshFailure(_A, "429"),))
    assert _report(refresh=failed).exit_code() == degraded
    assert _report(refresh=RefreshOutcome(histories={})).exit_code() == 0


@pytest.mark.parametrize(
    ("record", "verdict", "fetched", "code"),
    [
        pytest.param(NodeRecord(node_id=_A.hex), Verdict.UNKNOWN, True, 7, id="unseen"),
        pytest.param(NodeRecord(node_id=_A.hex), Verdict.UNKNOWN, False, 0, id="not-fetched"),
        pytest.param(NodeRecord(node_id=_A.hex), Verdict.OK, True, 0, id="seen"),
        pytest.param(None, Verdict.UNKNOWN, True, 0, id="not-in-database"),
        pytest.param(
            NodeRecord(node_id=_A.hex, archived_at=datetime(2026, 1, 1, tzinfo=UTC)),
            Verdict.UNKNOWN,
            True,
            0,
            id="archived",
        ),
    ],
)
def test_a_database_node_no_source_has_seen_exits_seven(
    record: NodeRecord | None, verdict: Verdict, fetched: bool, code: int
) -> None:
    """A db node no history or source heard was 'unknown' and exited 0, unlike mesh status."""
    (health,) = _report(verdict).nodes
    node = dataclasses.replace(health, node=dataclasses.replace(health.node, record=record))

    report = HealthReport(generated_at=_NOW, days=7, fetched=fetched, nodes=(node,))

    assert report.exit_code() == code


def test_without_fetching_there_are_no_failures() -> None:
    report = _report(Verdict.OK)

    assert report.source_failures == ()
    assert report.refresh_failures == ()


def test_a_recent_sighting_without_history_is_ok_not_unknown() -> None:
    node = MergedNode(node_id=_A, last_seen=_NOW.replace(minute=0) - timedelta(minutes=10))

    (health,) = _assess([node], {})

    assert health.verdict is Verdict.OK


def test_a_last_seen_in_the_future_does_not_hide_a_silent_node() -> None:
    """A wrong gateway clock made a node silent for 3 days look heard just now."""
    seen = {SOURCE_LORANET: _NOW + timedelta(days=3650), SOURCE_LORASTATS: _NOW - timedelta(days=3)}
    observations = [
        NodeObservation(node_id=_A, source=source, observed_at=_NOW, last_seen=last_seen)
        for source, last_seen in seen.items()
    ]
    node = merge_observations(_A, observations, now=_NOW)

    (health,) = _assess([node], {})

    assert health.verdict is Verdict.CRIT
    (silent,) = (finding for finding in health.findings if finding.code == "silent")
    assert silent.text.startswith("not heard for 3 d ")


def _settings(tmp_path: Path, db: Path) -> Settings:
    return Settings(db_path=db, cache_dir=tmp_path / "cache", contact="me+t@gmail.com")


def test_without_fetching_the_whole_fleet_counts_and_nothing_is_asked(
    tmp_path: Path, empty_ods: Path
) -> None:
    ods_write.write_database(
        empty_ods,
        nodes=[
            NodeRecord(node_id=_A.hex, short_name="A", long_name="Alpha").to_row(),
            NodeRecord(node_id=_B.hex, short_name="B", long_name="Bravo").to_row(),
        ],
        keys=[],
        backup=False,
    )
    settings = _settings(tmp_path, empty_ods)
    sole = HourBucket(
        int(time.time()) // HOUR_SECONDS * HOUR_SECONDS,
        receptions=30,
        gateways=MappingProxyType({_A.hex: 30}),
    )
    HistoryStore(settings.cache_dir / HISTORY_DIRNAME).update(
        _B, lambda _old: NodeHistory(node=_B, hours=(sole,))
    )
    client = CachedHTTPClient(cache_dir=settings.cache_dir, user_agent="mp/1 (+me+t@gmail.com)")
    with respx.mock:
        respx.get("https://example.invalid/").mock(return_value=httpx.Response(200, json=[]))
        client.get("https://example.invalid/")

    report = run_health(settings, HealthOptions(fetch=False, node_ids=(_A,)), client=client)

    (health,) = report.nodes
    assert health.node.short_name == "A"
    assert health.importance.sole_gateway_for == (_B,)
    assert (report.fetched, report.network_requests, report.status, report.refresh) == (
        False,
        0,
        None,
        None,
    )


def _hourly(node: NodeId, hours: int) -> NodeHistory:
    return _history(node, hours=tuple(HourBucket(_H - i * HOUR_SECONDS, 1) for i in range(hours)))


def test_rejudged_nodes_take_the_interval_of_the_refreshed_histories() -> None:
    stale = MergedNode(node_id=_A, age=timedelta(hours=4), role="CLIENT")
    untouched = MergedNode(node_id=_B, age=timedelta(hours=4), role="CLIENT")

    a, b = rejudged_nodes(
        [stale, untouched], {_A: _hourly(_A, 6)}, now=_NOW.timestamp(), floor=Thresholds()
    )

    assert a.cadence == Cadence(timedelta(hours=1), CadenceSource.HISTORY)
    assert a.availability is Availability.STALE
    assert a.thresholds.stale_after == timedelta(hours=2, minutes=15)
    assert b is untouched


def test_rejudged_nodes_keep_an_override_and_a_history_that_teaches_nothing() -> None:
    override = MergedNode(
        node_id=_A,
        age=timedelta(hours=4),
        cadence=Cadence(timedelta(hours=3), CadenceSource.OVERRIDE),
    )
    plain = MergedNode(node_id=_B, age=timedelta(hours=4))

    nodes = rejudged_nodes(
        [override, plain],
        {_A: _hourly(_A, 6), _B: _hourly(_B, 2)},
        now=_NOW.timestamp(),
        floor=Thresholds(),
    )

    assert nodes == (override, plain)


def test_rejudged_nodes_keep_the_floors() -> None:
    node = MergedNode(node_id=_A, age=timedelta(hours=4), role="CLIENT")
    floor = Thresholds(stale_after=timedelta(hours=5), offline_after=timedelta(hours=30))

    (rejudged,) = rejudged_nodes([node], {_A: _hourly(_A, 6)}, now=_NOW.timestamp(), floor=floor)

    assert rejudged.thresholds == floor
    assert rejudged.availability is Availability.ONLINE


class _SpyRefresher:
    """A stand-in for ``HealthRefresher`` that records how it was asked."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, object, bool]] = []

    def refresh(
        self, nodes: object, *, boots: object = None, gateway_check: bool = False
    ) -> RefreshOutcome:
        self.calls.append((nodes, boots, gateway_check))
        return RefreshOutcome(histories={})


def test_the_status_refreshes_never_run_a_gateway_check() -> None:
    report = StatusReport(
        generated_at=_NOW,
        nodes=(MergedNode(node_id=_A, lorastats_region="PL"),),
        thresholds=Thresholds(),
        failures=(),
    )
    refresher = _SpyRefresher()
    client = SimpleNamespace(stats=SimpleNamespace(network_requests=0))

    refresh_status_histories(report, refresher)  # type: ignore[arg-type]
    assess_status(report, refresher, client=client)  # type: ignore[arg-type]

    assert [gateway_check for _, _, gateway_check in refresher.calls] == [False, False]


def test_the_role_is_escaped_whichever_origin_wins() -> None:
    hostile = "ROUTER\nVerdict: OK"
    info = NodeInfoSeen(_NOW.timestamp(), "A", "Alpha", hostile)

    sources = _assess([MergedNode(node_id=_A, role=hostile)], {})
    nodeinfo = _assess([MergedNode(node_id=_A)], {_A: _history(_A, nodeinfo=info)})

    for health in (sources, nodeinfo):
        assert health[0].role == "ROUTER\\x0aVerdict: OK"
        assert all("\n" not in finding.text for finding in health[0].findings)
        assert all("\n" not in reason for reason in health[0].importance.reasons)


def test_a_stored_region_impact_maps_to_its_counts() -> None:
    impact = NodeImpact(
        node=_A.hex,
        resolution=Resolution(0x57, Confidence.HIGH, _A.hex),
        carried=40,
        carried_share=0.16,
        origins=(Dependant("a1", 0.9), Dependant("a2", 0.6)),
        gateways=(Dependant("g1", 0.7),),
        sole_first_hop_for=("a1", "a2", "a3"),
        sole_path_packets=5,
        only_gateway_for=(Dependant("a4", 0.6),),
        level=Level.HIGH,
    )

    mapped = region_importance(StoredImpact(impact, "Zachód", 1_760_000_000.0))

    assert mapped == RegionImportance(
        region="Zachód",
        as_of=1_760_000_000.0,
        level="high",
        carried_share=0.16,
        sole_first_hop_for=3,
        origins_relying=2,
        gateways_relying=1,
        only_gateway_for=1,
    )


@pytest.mark.parametrize(
    ("resolution", "expected"),
    [
        (None, "relay byte 0x57 was not seen as a relay"),
        (Resolution(0x57, Confidence.AMBIGUOUS, None), "relay byte 0x57 is ambiguous"),
        (Resolution(0x57, Confidence.UNKNOWN, None), "relay byte 0x57 is unknown"),
        (
            Resolution(0x57, Confidence.MEDIUM, "c0ffee57"),
            "relay byte 0x57 is attributed to c0ffee57",
        ),
    ],
)
def test_an_uncredited_relay_byte_reaches_the_region_importance(
    resolution: Resolution | None, expected: str
) -> None:
    """Round 75 L1: the share is zero because of the byte, not because it relayed nothing."""
    impact = NodeImpact(
        node=_A.hex,
        resolution=resolution,
        carried=0,
        carried_share=0.0,
        origins=(),
        gateways=(),
        sole_first_hop_for=("a1",),
        sole_path_packets=0,
        only_gateway_for=(),
        level=Level.HIGH,
    )

    mapped = region_importance(StoredImpact(impact, "PL", 1_760_000_000.0))

    assert mapped.uncredited_byte == expected


def test_region_importance_reaches_the_reported_nodes_importance() -> None:
    network = RegionImportance(region="PL", as_of=_NOW.timestamp(), level="high", carried_share=0.2)

    (health,) = assess_nodes(
        [MergedNode(node_id=_A)],
        {},
        fleet=(_A,),
        now=_NOW.timestamp(),
        days=7,
        region={_A: network},
    )

    assert (health.importance.level, health.importance.network) == ("high", network)


_UPDATED = _NOW - timedelta(days=2)


def _template_record(**fields: object) -> NodeRecord:
    base: dict[str, object] = {
        "node_id": _A.hex,
        "short_name": "A",
        "long_name": "Alpha",
        "role": "CLIENT",
        "hw_model": "HELTEC_V3",
        "management": ManagementMode.TEMPLATE,
        "firmware_version": "2.7.15",
        "last_updated_ts": _UPDATED,
    }
    base.update(fields)
    return NodeRecord(**base)  # type: ignore[arg-type]


def _renamed(long_name: str = "Beta") -> dict[NodeId, NodeHistory]:
    info = NodeInfoSeen(_NOW.timestamp() - 3600, "A", long_name, "CLIENT")
    return {_A: _history(_A, nodeinfo=info)}


@pytest.mark.parametrize(
    ("fields", "findings"),
    [
        pytest.param({"management": ManagementMode.OBSERVED}, 0, id="observed"),
        pytest.param({"archived_at": _UPDATED}, 0, id="archived"),
        pytest.param({"firmware_version": ""}, 0, id="never-filled"),
        pytest.param({"last_updated_ts": None}, 0, id="filled-by-a-website"),
        pytest.param({}, 1, id="filled"),
    ],
)
def test_drift_is_judged_only_for_active_template_rows_a_device_run_filled(
    fields: dict[str, object], findings: int
) -> None:
    node = MergedNode(node_id=_A, record=_template_record(**fields))

    (health,) = _assess([node], _renamed())

    assert [d.field for d in health.drift] == ["long_name"] * findings


def test_drift_never_changes_the_verdict_or_the_exit_code() -> None:
    node = MergedNode(node_id=_A, record=_template_record(), last_seen=_NOW - timedelta(minutes=5))

    (health,) = _assess([node], _renamed())
    report = HealthReport(generated_at=_NOW, days=7, fetched=False, nodes=(health,))

    assert health.drift
    assert health.verdict is Verdict.OK
    assert report.exit_code() == 0


def test_hardware_drift_uses_the_status_view_and_when_its_source_saw_the_node() -> None:
    seen = _NOW - timedelta(minutes=10)
    node = MergedNode(
        node_id=_A,
        record=_template_record(),
        hw_model="T_ECHO",
        hw_model_seen=seen,
        last_seen=_NOW - timedelta(minutes=1),
        sources=("loranet",),
    )

    (health,) = _assess([node], {})

    assert [(d.field, d.observed, d.seen_at) for d in health.drift] == [
        ("hw_model", "T_ECHO", seen.timestamp())
    ]


@pytest.mark.parametrize(
    "hw_model_seen",
    [
        pytest.param(_UPDATED - timedelta(days=1), id="before-the-row"),
        pytest.param(None, id="undated"),
    ],
)
def test_a_hardware_model_not_seen_after_the_row_is_not_drift(
    hw_model_seen: datetime | None,
) -> None:
    """A newer source without a hardware model does not make an older one's model current."""
    node = MergedNode(
        node_id=_A,
        record=_template_record(),
        hw_model="T_ECHO",
        hw_model_seen=hw_model_seen,
        last_seen=_NOW - timedelta(minutes=5),
        sources=("loranet", "lorastats"),
    )

    (health,) = _assess([node], {})

    assert [d.field for d in health.drift] == []


def test_drift_without_fetching_uses_the_stored_node_info() -> None:
    node = MergedNode(node_id=_A, record=_template_record(), sources=(), hw_model=None)

    (health,) = _assess([node], _renamed())

    assert [d.field for d in health.drift] == ["long_name"]


def test_a_critical_fleet_key_finding_leaves_the_exit_code_alone() -> None:
    """Q3: health reports key findings but never exits 7 for them (`mesh network keys` exits 6)."""
    keys = FleetKeySummary(
        our_key_elsewhere=1,
        clones_with_ours=1,
        other_key_on_ours=0,
        critical=2,
        findings=(),
        ages=(),
        checked=True,
    )
    (health,) = _report(Verdict.OK).nodes

    report = HealthReport(
        generated_at=_NOW,
        days=7,
        fetched=False,
        nodes=(health,),
        keys=keys,
        key_notes=("PL: key data not refreshed: 503",),
    )

    assert report.exit_code() == 0


def test_run_health_without_fetching_carries_a_key_summary(tmp_path: Path, empty_ods: Path) -> None:
    ods_write.write_database(
        empty_ods,
        nodes=[NodeRecord(node_id=_A.hex, short_name="A", long_name="Alpha").to_row()],
        keys=[],
        backup=False,
    )
    settings = _settings(tmp_path, empty_ods)
    client = CachedHTTPClient(cache_dir=settings.cache_dir, user_agent="mp/1 (+me+t@gmail.com)")

    report = run_health(settings, HealthOptions(fetch=False, node_ids=(_A,)), client=client)

    assert report.keys is not None
    assert report.keys.checked is False
    assert report.network_requests == 0
    assert report.key_notes == (
        "no lorastats region is known for our nodes (run `mesh status` once): "
        "key data not refreshed",
    )


def test_the_key_summary_covers_every_active_node_at_the_current_time(
    tmp_path: Path, empty_ods: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only _A is reported, but the key summary is the whole active fleet's, as of now."""
    ods_write.write_database(
        empty_ods,
        nodes=[
            NodeRecord(node_id=_A.hex, short_name="A", long_name="Alpha").to_row(),
            NodeRecord(node_id=_B.hex, short_name="B", long_name="Bravo").to_row(),
        ],
        keys=[],
        backup=False,
    )
    settings = _settings(tmp_path, empty_ods)
    client = CachedHTTPClient(cache_dir=settings.cache_dir, user_agent="mp/1 (+me+t@gmail.com)")
    calls: list[dict[str, object]] = []

    def spy(_settings: Settings, **kwargs: object) -> tuple[None, tuple[str, ...]]:
        calls.append(kwargs)
        return None, ()

    monkeypatch.setattr(health_report_module, "fleet_key_summary", spy)
    before = time.time()

    run_health(settings, HealthOptions(fetch=False, node_ids=(_A,)), client=client)

    (call,) = calls
    assert call["active"] == (_A, _B)
    assert call["fetch"] is False
    assert before <= cast("float", call["now"]) <= time.time()

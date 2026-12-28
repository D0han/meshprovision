"""Tests for meshprovision.status.merge and meshprovision.status.render."""

from __future__ import annotations

import io
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone

import pytest
from rich.console import Console

from meshprovision.datasources.base import SOURCE_LORANET, SOURCE_LORASTATS
from meshprovision.datasources.models import NodeObservation
from meshprovision.db.nodes import NodeRecord
from meshprovision.errors import DataSourceError, HttpError, MissingContactError
from meshprovision.nodeid import NodeId
from meshprovision.status import render, timefmt
from meshprovision.status.merge import (
    SOURCE_PRIORITY,
    Availability,
    MergedNode,
    Thresholds,
    _isoformat_z,
    _order_by_recency,
    classify_age,
    humanize_age,
    merge_all,
    merge_observations,
)
from meshprovision.status.report import (
    SourceFailure,
    StatusReport,
    build_report,
    collect_observations,
)

pytestmark = pytest.mark.unit

NID = NodeId.from_hex("deadbe01")
NOW = datetime(2026, 8, 25, 12, 0, 0, tzinfo=UTC)

# A timestamp whose offset is neither UTC nor this machine's local zone, so
# that a dropped ``.astimezone(UTC)`` is observable in the rendered string
# instead of being masked by the test host's own timezone.
OFFSET_TIMESTAMP = datetime(2026, 8, 25, 8, 14, 10, tzinfo=timezone(timedelta(hours=5)))
OFFSET_TIMESTAMP_Z = "2026-08-25T03:14:10Z"
# OFFSET_TIMESTAMP normalizes to 2026-08-25T03:14:10Z; Europe/Warsaw is
# UTC+2 in August (CEST), so the localized form is 05:14:10.
OFFSET_TIMESTAMP_WARSAW = "2026-08-25 05:14:10 CEST"
OFFSET_TIMESTAMP_WARSAW_NO_ZONE = "2026-08-25 05:14:10"


@pytest.fixture
def local_tz(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Pin the process's local timezone to Europe/Warsaw for a deterministic assertion.

    Local-time rendering (:mod:`meshprovision.status.timefmt`) reads the
    machine's zone via ``datetime.astimezone()`` with no argument, which
    in turn follows the standard ``TZ`` environment variable -- pinning
    it here (and calling ``time.tzset()`` to make glibc notice) is what
    makes the rendered string deterministic across test hosts.
    """
    monkeypatch.setenv("TZ", "Europe/Warsaw")
    time.tzset()
    try:
        yield
    finally:
        time.tzset()


def _obs(source: str, **kwargs) -> NodeObservation:  # noqa: ANN003
    return NodeObservation(node_id=NID, source=source, observed_at=NOW, **kwargs)


# ---------------------------------------------------------------------------
# merge_observations.
# ---------------------------------------------------------------------------


def test_loranet_only() -> None:
    obs = _obs(SOURCE_LORANET, battery_level=90, last_seen=NOW - timedelta(minutes=5))
    merged = merge_observations(NID, [obs], now=NOW)
    assert merged.battery_level == 90
    assert merged.sources == (SOURCE_LORANET,)


def test_lorastats_only() -> None:
    obs = _obs(SOURCE_LORASTATS, short_name="abcd", last_seen=NOW - timedelta(minutes=5))
    merged = merge_observations(NID, [obs], now=NOW)
    assert merged.short_name == "abcd"
    assert merged.sources == (SOURCE_LORASTATS,)


def test_loranet_wins_for_telemetry() -> None:
    loranet_obs = _obs(SOURCE_LORANET, battery_level=50, last_seen=NOW - timedelta(minutes=10))
    lorastats_obs = _obs(SOURCE_LORASTATS, battery_level=99, last_seen=NOW - timedelta(minutes=1))
    merged = merge_observations(NID, [lorastats_obs, loranet_obs], now=NOW)
    assert merged.battery_level == 50


def test_most_recent_last_seen_wins_and_names_source() -> None:
    loranet_obs = _obs(SOURCE_LORANET, last_seen=NOW - timedelta(hours=2))
    lorastats_obs = _obs(SOURCE_LORASTATS, last_seen=NOW - timedelta(minutes=1))
    merged = merge_observations(NID, [loranet_obs, lorastats_obs], now=NOW)
    assert merged.last_seen == NOW - timedelta(minutes=1)
    assert merged.last_seen_source == SOURCE_LORASTATS


def test_a_last_seen_in_the_future_is_ignored() -> None:
    """A gateway with a wrong clock kept a node that went silent online, "in the future"."""
    future = _obs(SOURCE_LORANET, short_name="FUTR", last_seen=NOW + timedelta(days=3650))
    stale = _obs(SOURCE_LORASTATS, short_name="OLD", last_seen=NOW - timedelta(days=3))

    merged = merge_observations(NID, [future, stale], now=NOW)
    alone = merge_observations(NID, [future], now=NOW)

    assert (merged.last_seen, merged.last_seen_source) == (stale.last_seen, SOURCE_LORASTATS)
    assert (merged.availability, merged.age_text) == (Availability.OFFLINE, "3 days ago")
    assert merged.short_name == "OLD"
    assert (alone.last_seen, alone.availability, alone.age_text) == (
        None,
        Availability.UNKNOWN,
        "never",
    )


def test_a_last_seen_up_to_5_minutes_ahead_still_counts() -> None:
    skewed = _obs(SOURCE_LORANET, last_seen=NOW + timedelta(minutes=5))

    merged = merge_observations(NID, [skewed], now=NOW)

    assert (merged.last_seen, merged.availability) == (skewed.last_seen, Availability.ONLINE)


def test_sources_reported_in_priority_order() -> None:
    loranet_obs = _obs(SOURCE_LORANET, last_seen=NOW)
    lorastats_obs = _obs(SOURCE_LORASTATS, last_seen=NOW)
    merged = merge_observations(NID, [lorastats_obs, loranet_obs], now=NOW)
    assert merged.sources == (SOURCE_LORANET, SOURCE_LORASTATS)
    assert SOURCE_PRIORITY == (SOURCE_LORANET, SOURCE_LORASTATS)


def test_unobserved_node_in_database() -> None:
    record = NodeRecord(node_id="deadbe01")
    merged = merge_observations(NID, [], record=record, now=NOW)
    assert merged.availability is Availability.UNKNOWN
    assert merged.in_database is True
    assert merged.observed is False


def test_unobserved_node_falls_back_to_database_names() -> None:
    """No source has ever seen this node, but its DB row has names.

    Regression test for `mesh status` showing "-" for Short/Long on a
    node whose names are known -- just not from loranet/lorastats.
    """
    record = NodeRecord(node_id="deadbe01", short_name="MT01", long_name="Meshtastic MT01")
    merged = merge_observations(NID, [], record=record, now=NOW)
    assert merged.short_name == "MT01"
    assert merged.long_name == "Meshtastic MT01"
    assert merged.sources == ()
    assert merged.availability is Availability.UNKNOWN


def test_observed_name_beats_database_name() -> None:
    """A live-reported name still wins over the database's own row."""
    record = NodeRecord(node_id="deadbe01", short_name="MT01", long_name="Meshtastic MT01")
    obs = _obs(SOURCE_LORANET, short_name="LNET", long_name="Loranet Long Name", last_seen=NOW)
    merged = merge_observations(NID, [obs], record=record, now=NOW)
    assert merged.short_name == "LNET"
    assert merged.long_name == "Loranet Long Name"


def test_observation_with_no_name_still_falls_back_to_database() -> None:
    """A node observed for telemetry but with no reported name gets the DB name."""
    record = NodeRecord(node_id="deadbe01", short_name="MT01", long_name="Meshtastic MT01")
    obs = _obs(SOURCE_LORANET, battery_level=90, last_seen=NOW)
    merged = merge_observations(NID, [obs], record=record, now=NOW)
    assert merged.short_name == "MT01"
    assert merged.long_name == "Meshtastic MT01"
    assert merged.sources == (SOURCE_LORANET,)


def test_blank_database_name_still_renders_as_unknown() -> None:
    """A DB row with names left at their default ("") is absent, not a real name."""
    record = NodeRecord(node_id="deadbe01")
    merged = merge_observations(NID, [], record=record, now=NOW)
    assert merged.short_name is None
    assert merged.long_name is None


def test_classify_age_boundaries() -> None:
    thresholds = Thresholds()
    assert classify_age(thresholds.stale_after, thresholds) is Availability.ONLINE
    just_past_stale = thresholds.stale_after + timedelta(seconds=1)
    assert classify_age(just_past_stale, thresholds) is Availability.STALE
    assert classify_age(thresholds.offline_after, thresholds) is Availability.STALE
    just_past_offline = thresholds.offline_after + timedelta(seconds=1)
    assert classify_age(just_past_offline, thresholds) is Availability.OFFLINE
    assert classify_age(timedelta(seconds=-5), thresholds) is Availability.ONLINE
    assert classify_age(None, thresholds) is Availability.UNKNOWN


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (None, "never"),
        (-5, "in the future"),
        (0, "just now"),
        (59, "just now"),
        (60, "1 minute ago"),
        (3599, "59 minutes ago"),
        (3600, "1 hour ago"),
        (86399, "23 hours ago"),
        (86400, "1 day ago"),
    ],
)
def test_humanize_age_boundaries(seconds: int | None, expected: str) -> None:
    age = None if seconds is None else timedelta(seconds=seconds)
    assert humanize_age(age) == expected


def test_humanize_age_plural_singular() -> None:
    assert humanize_age(timedelta(minutes=1)) == "1 minute ago"
    assert humanize_age(timedelta(minutes=2)) == "2 minutes ago"
    assert humanize_age(timedelta(hours=1)) == "1 hour ago"
    assert humanize_age(timedelta(hours=2)) == "2 hours ago"
    assert humanize_age(timedelta(days=1)) == "1 day ago"
    assert humanize_age(timedelta(days=2)) == "2 days ago"


def test_thresholds_validation_errors() -> None:
    with pytest.raises(ValueError, match="positive"):
        Thresholds(stale_after=timedelta(0))
    with pytest.raises(ValueError, match="positive"):
        Thresholds(offline_after=timedelta(0))
    with pytest.raises(ValueError, match="strictly less"):
        Thresholds(stale_after=timedelta(hours=5), offline_after=timedelta(hours=1))
    with pytest.raises(ValueError, match="strictly less"):
        Thresholds(stale_after=timedelta(hours=3), offline_after=timedelta(hours=3))


def test_default_status_thresholds_are_two_and_twenty_four_hours() -> None:
    """The documented ``mesh status`` defaults: ONLINE under 2h, OFFLINE past 24h."""
    thresholds = Thresholds()

    assert thresholds.stale_after == timedelta(hours=2)
    assert thresholds.offline_after == timedelta(hours=24)


def test_thresholds_from_hours() -> None:
    thresholds = Thresholds.from_hours(1, 5)
    assert thresholds.stale_after == timedelta(hours=1)
    assert thresholds.offline_after == timedelta(hours=5)


def _node(hex_id: str, availability: Availability) -> MergedNode:
    return MergedNode(node_id=NodeId.from_hex(hex_id), availability=availability)


def test_status_report_counts_nodes_by_availability() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(
            _node("a0000001", Availability.ONLINE),
            _node("a0000002", Availability.ONLINE),
            _node("a0000003", Availability.STALE),
            _node("a0000004", Availability.UNKNOWN),
        ),
        thresholds=Thresholds(),
    )

    assert dict(report.counts) == {
        Availability.ONLINE: 2,
        Availability.STALE: 1,
        Availability.OFFLINE: 0,
        Availability.UNKNOWN: 1,
    }


def test_status_report_summary_is_exactly_the_breakdown_when_nothing_else_happened() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(_node("a0000001", Availability.ONLINE), _node("a0000002", Availability.UNKNOWN)),
        thresholds=Thresholds(),
    )

    assert report.summary() == "2 node(s): 1 online, 0 stale, 0 offline, 1 unknown"


def test_status_report_summary_counts_source_failures() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        failures=(SourceFailure(source="loranet", message="boom"),),
    )

    assert report.summary().endswith("; 1 source failure(s)")


def _rendered_row(node: MergedNode) -> dict[str, str]:
    table = render.build_table(
        StatusReport(generated_at=NOW, nodes=(node,), thresholds=Thresholds())
    )
    return {str(column.header): str(next(iter(column.cells))) for column in table.columns}


_SEEN_BY = "Seen By\n1d/7d/30d"
_METRIC_COLUMNS = ("Metrics", "Batt", "Volt", "ChUtil", "AirTx", _SEEN_BY, "Uptime")


def test_status_table_metric_cells_carry_their_units() -> None:
    node = MergedNode(
        node_id=NodeId.from_hex("a0000001"),
        availability=Availability.ONLINE,
        battery_level=87,
        voltage=4.1,
        channel_utilization=12.34,
        air_util_tx=1.0,
        seen_by_counts=(1, 2, 3),
        last_device_metrics=NOW - timedelta(hours=3),
        last_boot=NOW - timedelta(days=2, hours=5),
    )

    row = _rendered_row(node)

    assert {column: row[column] for column in _METRIC_COLUMNS} == {
        "Metrics": "3 hours ago",
        "Batt": "87%",
        "Volt": "4.10V",
        "ChUtil": "12.3%",
        "AirTx": "1.0%",
        _SEEN_BY: "1/2/3",
        "Uptime": "2d 5h",
    }


def test_status_table_metric_cells_show_a_dash_when_unknown() -> None:
    row = _rendered_row(_node("a0000001", Availability.UNKNOWN))

    assert {row[column] for column in _METRIC_COLUMNS} == {"-"}


def test_status_table_caption_has_no_empty_state_line_when_nodes_are_listed() -> None:
    report = StatusReport(
        generated_at=NOW, nodes=(_node("a0000001", Availability.UNKNOWN),), thresholds=Thresholds()
    )

    caption = str(render.build_table(report).caption)

    assert "No nodes in the database" not in caption
    assert "No active nodes" not in caption


def test_render_json_indents_by_two_spaces() -> None:
    text = render.render_json(StatusReport(generated_at=NOW, nodes=(), thresholds=Thresholds()))

    assert text.splitlines()[1].startswith('  "')
    assert json.loads(text)["counts"]["online"] == 0


def test_merged_node_to_json_dict_never_contains_secrets() -> None:
    record = NodeRecord(node_id="deadbe01", ble_pin="012345", authorized_admin_keys=("A_pub",))
    obs = _obs(SOURCE_LORANET, last_seen=NOW)
    merged = merge_observations(NID, [obs], record=record, now=NOW)
    payload = merged.to_json_dict()
    text = str(payload)
    assert "012345" not in text
    assert "key_ref" not in text
    assert "A_pub" not in text
    assert payload["database"] == {
        "short_name": "",
        "long_name": "",
        "role": "CLIENT",
        "region": "EU_868",
        "management": "observed",
    }


def test_to_json_dict_top_level_name_falls_back_while_database_stays_the_raw_row() -> None:
    """The top-level name may fall back to the DB row; `"database"` never does.

    An unobserved node's top-level ``short_name``/``long_name`` come from
    the fallback (rule 4a), while the nested ``"database"`` object always
    reflects the row exactly as stored -- here the two happen to agree.
    """
    record = NodeRecord(node_id="deadbe01", short_name="MT01", long_name="Meshtastic MT01")
    merged = merge_observations(NID, [], record=record, now=NOW)
    payload = merged.to_json_dict()
    assert payload["short_name"] == "MT01"
    assert payload["long_name"] == "Meshtastic MT01"
    assert payload["database"]["short_name"] == "MT01"
    assert payload["database"]["long_name"] == "Meshtastic MT01"


def test_merged_node_management_is_none_when_not_in_database() -> None:
    obs = _obs(SOURCE_LORANET, last_seen=NOW)
    merged = merge_observations(NID, [obs], record=None, now=NOW)
    assert merged.management is None
    assert merged.to_json_dict()["database"] is None


def test_merge_all_preserves_caller_order_never_re_sorts() -> None:
    nid_a = NodeId.from_hex("aaaaaaaa")
    nid_b = NodeId.from_hex("bbbbbbbb")
    merged = merge_all({}, node_ids=[nid_b, nid_a], now=NOW)
    assert [m.node_id for m in merged] == [nid_b, nid_a]


def test_merge_all_tolerates_an_entirely_absent_source_key() -> None:
    """A source key missing from the mapping must not drop the later sources.

    Covers both ways a source can contribute nothing: the higher-priority
    ``loranet`` key is absent altogether, and ``emptysource`` is present
    but has no entry for this node. Neither may stop the scan, so every
    remaining source -- including an unrecognized extra one -- is still
    gathered.
    """
    lorastats_obs = _obs(SOURCE_LORASTATS, last_seen=NOW - timedelta(minutes=3))
    extra_obs = _obs("othersource", battery_level=64)

    merged = merge_all(
        {
            SOURCE_LORASTATS: {NID: lorastats_obs},
            "emptysource": {},
            "othersource": {NID: extra_obs},
        },
        node_ids=[NID],
        now=NOW,
    )

    assert merged[0].sources == (SOURCE_LORASTATS, "othersource")
    assert merged[0].last_seen == NOW - timedelta(minutes=3)
    assert merged[0].battery_level == 64


def test_merge_all_passes_custom_thresholds_through() -> None:
    """The ``thresholds`` argument must reach ``merge_observations``.

    The node below is ``STALE`` under the default floors (its role's
    interval gives 6 h 45 m) and ``ONLINE`` under higher custom floors, so a
    dropped passthrough that falls back to the default is visible in the
    classification.
    """
    obs = _obs(SOURCE_LORANET, last_seen=NOW - timedelta(hours=8))
    thresholds = Thresholds(stale_after=timedelta(hours=9), offline_after=timedelta(hours=30))

    default_merged = merge_all({SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW)
    custom_merged = merge_all(
        {SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW, thresholds=thresholds
    )

    assert default_merged[0].availability is Availability.STALE
    assert custom_merged[0].availability is Availability.ONLINE


def test_merge_observations_requires_timezone_aware_now() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        merge_observations(NID, [], now=datetime(2026, 1, 1))  # noqa: DTZ001


def test_merge_observations_carries_every_field_through() -> None:
    """Every ``MergedNode`` field must be wired from the winning observation.

    Guards the final ``MergedNode(...)`` construction as a whole: a
    regression that drops any single field back to its ``None`` default
    is silent everywhere else, because a merged node with one missing
    field still renders and still serializes.
    """
    last_seen = NOW - timedelta(minutes=30)
    loranet_obs = _obs(
        SOURCE_LORANET,
        last_seen=last_seen,
        short_name="LNET",
        long_name="Loranet Long Name",
        hw_model="HELTEC_V3",
        role="ROUTER",
        region="EU_868",
        firmware_version="2.7.11",
        latitude=52.2297,
        longitude=21.0122,
        altitude=113,
        battery_level=77,
        voltage=4.05,
        channel_utilization=12.5,
        air_util_tx=3.25,
        neighbor_count=6,
        uptime_seconds=98765,
    )
    lorastats_obs = _obs(
        SOURCE_LORASTATS,
        last_seen=NOW - timedelta(hours=6),
        short_name="LSTA",
        long_name="Lorastats Long Name",
        hw_model="TBEAM",
        role="CLIENT",
        region="US",
        firmware_version="2.6.0",
        latitude=50.0619,
        longitude=19.9369,
        altitude=219,
        battery_level=41,
        voltage=3.71,
        channel_utilization=44.5,
        air_util_tx=9.75,
        neighbor_count=2,
        uptime_seconds=12345,
    )
    record = NodeRecord(node_id="deadbe01")

    merged = merge_observations(NID, [lorastats_obs, loranet_obs], record=record, now=NOW)

    assert merged.node_id == NID
    assert merged.record is record
    assert merged.sources == (SOURCE_LORANET, SOURCE_LORASTATS)
    assert merged.short_name == "LNET"
    assert merged.long_name == "Loranet Long Name"
    assert merged.hw_model == "HELTEC_V3"
    assert merged.hw_model_seen == last_seen
    assert merged.role == "ROUTER"
    assert merged.region == "EU_868"
    assert merged.firmware_version == "2.7.11"
    assert merged.latitude == 52.2297
    assert merged.longitude == 21.0122
    assert merged.altitude == 113
    assert merged.battery_level == 77
    assert merged.voltage == 4.05
    assert merged.channel_utilization == 12.5
    assert merged.air_util_tx == 3.25
    assert merged.neighbor_count == 6
    assert merged.uptime_seconds == 98765
    assert merged.last_seen == last_seen
    assert merged.last_seen_source == SOURCE_LORANET
    assert merged.age == timedelta(minutes=30)
    assert merged.age_text == "30 minutes ago"
    assert merged.availability is Availability.ONLINE


def test_more_recent_observation_wins_for_identity_fields() -> None:
    """A renamed node shows its newest name, even from a lower-priority source.

    This is the module docstring's headline example: identity fields
    resolve in *recency* order, not :data:`SOURCE_PRIORITY` order, while
    telemetry fields still resolve by priority.
    """
    stale_loranet = _obs(
        SOURCE_LORANET,
        last_seen=NOW - timedelta(hours=8),
        short_name="OLD_",
        long_name="Old Name",
        battery_level=11,
    )
    fresh_lorastats = _obs(
        SOURCE_LORASTATS,
        last_seen=NOW - timedelta(minutes=1),
        short_name="NEW_",
        long_name="New Name",
        battery_level=22,
    )

    merged = merge_observations(NID, [stale_loranet, fresh_lorastats], now=NOW)

    assert merged.short_name == "NEW_"
    assert merged.long_name == "New Name"
    assert merged.battery_level == 11


def test_every_identity_field_follows_recency_not_priority() -> None:
    stale_loranet = _obs(
        SOURCE_LORANET,
        last_seen=NOW - timedelta(hours=8),
        hw_model="RAK4631",
        role="CLIENT",
        region="EU_868",
        firmware_version="2.5.0",
        latitude=50.0,
        longitude=19.0,
        altitude=200,
    )
    fresh_lorastats = _obs(
        SOURCE_LORASTATS,
        last_seen=NOW - timedelta(minutes=1),
        hw_model="HELTEC_V3",
        role="ROUTER",
        region="EU_433",
        firmware_version="2.7.11",
        latitude=52.0,
        longitude=21.0,
        altitude=100,
    )

    merged = merge_observations(NID, [stale_loranet, fresh_lorastats], now=NOW)

    assert (merged.hw_model, merged.role, merged.region, merged.firmware_version) == (
        "HELTEC_V3",
        "ROUTER",
        "EU_433",
        "2.7.11",
    )
    assert (merged.latitude, merged.longitude, merged.altitude) == (52.0, 21.0, 100)


def test_the_hardware_model_keeps_the_time_its_own_source_saw_the_node() -> None:
    older = NOW - timedelta(days=3)
    loranet = _obs(SOURCE_LORANET, last_seen=older, hw_model="RAK4631")
    lorastats = _obs(SOURCE_LORASTATS, last_seen=NOW - timedelta(minutes=5))

    merged = merge_observations(NID, [loranet, lorastats], now=NOW)

    assert merged.hw_model == "RAK4631"
    assert merged.hw_model_seen == older
    assert merged.last_seen == NOW - timedelta(minutes=5)


def test_order_by_recency_is_most_recent_first_with_none_last() -> None:
    oldest = _obs(SOURCE_LORANET, last_seen=NOW - timedelta(hours=5), short_name="old_")
    never = _obs(SOURCE_LORANET, last_seen=None, short_name="none")
    newest = _obs(SOURCE_LORASTATS, last_seen=NOW - timedelta(minutes=1), short_name="new_")

    ordered = _order_by_recency([oldest, never, newest])

    assert [obs.short_name for obs in ordered] == ["new_", "old_", "none"]


def test_identity_fields_skip_an_observation_without_last_seen() -> None:
    """An observation with no ``last_seen`` must not outrank a dated one."""
    undated_loranet = _obs(SOURCE_LORANET, last_seen=None, short_name="NULL")
    dated = _obs(SOURCE_LORASTATS, last_seen=NOW - timedelta(hours=3), short_name="SEEN")

    merged = merge_observations(NID, [undated_loranet, dated], now=NOW)

    assert merged.short_name == "SEEN"


def test_last_seen_falls_through_a_higher_priority_source_that_has_none() -> None:
    """A missing ``last_seen`` on loranet must not abandon the whole scan."""
    loranet_obs = _obs(SOURCE_LORANET, last_seen=None, battery_level=50)
    lorastats_obs = _obs(SOURCE_LORASTATS, last_seen=NOW - timedelta(minutes=10))

    merged = merge_observations(NID, [loranet_obs, lorastats_obs], now=NOW)

    assert merged.last_seen == NOW - timedelta(minutes=10)
    assert merged.last_seen_source == SOURCE_LORASTATS
    assert merged.availability is Availability.ONLINE
    assert merged.age_text == "10 minutes ago"


def test_last_seen_exact_tie_goes_to_the_higher_priority_source() -> None:
    tied = NOW - timedelta(minutes=7)
    loranet_obs = _obs(SOURCE_LORANET, last_seen=tied)
    lorastats_obs = _obs(SOURCE_LORASTATS, last_seen=tied)

    merged = merge_observations(NID, [lorastats_obs, loranet_obs], now=NOW)

    assert merged.last_seen == tied
    assert merged.last_seen_source == SOURCE_LORANET


def test_observed_node_that_no_source_has_ever_dated() -> None:
    """Observed but with no ``last_seen`` anywhere is ``UNKNOWN``, not ``ONLINE``."""
    loranet_obs = _obs(SOURCE_LORANET, last_seen=None, battery_level=50)
    lorastats_obs = _obs(SOURCE_LORASTATS, last_seen=None, short_name="abcd")

    merged = merge_observations(NID, [loranet_obs, lorastats_obs], now=NOW)

    assert merged.last_seen is None
    assert merged.last_seen_source is None
    assert merged.age is None
    assert merged.age_text == "never"
    assert merged.availability is Availability.UNKNOWN
    assert merged.observed is True
    assert merged.battery_level == 50
    assert merged.short_name == "abcd"


def test_isoformat_z_normalizes_a_non_utc_offset() -> None:
    assert _isoformat_z(OFFSET_TIMESTAMP) == OFFSET_TIMESTAMP_Z
    assert _isoformat_z(None) is None


def test_to_json_dict_last_seen_is_utc_normalized() -> None:
    obs = _obs(SOURCE_LORANET, last_seen=OFFSET_TIMESTAMP)
    merged = merge_observations(NID, [obs], now=NOW)
    assert merged.to_json_dict()["last_seen"] == OFFSET_TIMESTAMP_Z


# ---------------------------------------------------------------------------
# timefmt.
# ---------------------------------------------------------------------------


def test_format_local_renders_the_full_form_by_default(local_tz: None) -> None:
    assert timefmt.format_local(OFFSET_TIMESTAMP) == OFFSET_TIMESTAMP_WARSAW


def test_format_local_shortens_to_time_only_on_the_same_local_date(local_tz: None) -> None:
    reference = datetime(2026, 8, 25, 3, 0, 0, tzinfo=UTC)  # same local date as OFFSET_TIMESTAMP
    assert timefmt.format_local(OFFSET_TIMESTAMP, reference=reference) == "05:14:10"


def test_format_local_keeps_the_full_form_on_a_different_local_date(local_tz: None) -> None:
    reference = datetime(2026, 8, 26, 3, 0, 0, tzinfo=UTC)  # a different local date
    assert timefmt.format_local(OFFSET_TIMESTAMP, reference=reference) == OFFSET_TIMESTAMP_WARSAW


def test_format_local_include_zone_false_omits_the_zone_abbreviation(local_tz: None) -> None:
    assert (
        timefmt.format_local(OFFSET_TIMESTAMP, include_zone=False)
        == OFFSET_TIMESTAMP_WARSAW_NO_ZONE
    )


def test_format_local_include_zone_false_still_shortens_on_the_same_local_date(
    local_tz: None,
) -> None:
    """The same-day short form never carries a zone either way -- include_zone changes nothing."""
    reference = datetime(2026, 8, 25, 3, 0, 0, tzinfo=UTC)  # same local date as OFFSET_TIMESTAMP
    assert (
        timefmt.format_local(OFFSET_TIMESTAMP, reference=reference, include_zone=False)
        == "05:14:10"
    )


def test_local_tz_abbreviation(local_tz: None) -> None:
    assert timefmt.local_tz_abbreviation(OFFSET_TIMESTAMP) == "CEST"


# ---------------------------------------------------------------------------
# StatusReport.
# ---------------------------------------------------------------------------


def test_status_report_counts_zero_fill_every_availability() -> None:
    report = build_report(records={}, observations_by_source={}, node_ids=[], now=NOW)
    counts = report.counts
    for avail in Availability:
        assert avail in counts
    assert counts[Availability.ONLINE] == 0


def test_status_report_has_offline_degraded() -> None:
    record = NodeRecord(node_id="deadbe01")
    obs = _obs(SOURCE_LORANET, last_seen=NOW - timedelta(days=3))
    report = build_report(
        records={NID: record},
        observations_by_source={SOURCE_LORANET: {NID: obs}},
        node_ids=[NID],
        now=NOW,
    )
    assert report.has_alarm is True
    assert report.exit_code() == 7


def test_status_report_exit_code_with_and_without_fail_on_offline() -> None:
    obs = _obs(SOURCE_LORANET, last_seen=NOW - timedelta(days=3))
    report = build_report(
        records={},
        observations_by_source={SOURCE_LORANET: {NID: obs}},
        node_ids=[NID],
        now=NOW,
    )
    assert report.exit_code(fail_on_offline=True) != 0
    assert report.exit_code(fail_on_offline=False) == 0


def test_a_database_node_no_source_has_seen_exits_seven() -> None:
    """A db node never seen was UNKNOWN, not offline: exit 0 despite --fail-on-offline."""
    report = build_report(
        records={NID: NodeRecord(node_id="deadbe01")},
        observations_by_source={},
        node_ids=[NID],
        now=NOW,
    )

    assert (report.unseen, report.counts[Availability.OFFLINE]) == (1, 0)
    assert report.exit_code(fail_on_offline=True) == 7
    assert report.exit_code(fail_on_offline=False) == 0
    assert report.summary() == (
        "1 node(s): 0 online, 0 stale, 0 offline, 1 unknown; "
        "1 database node(s) without a last-seen time"
    )
    assert render.report_to_json_dict(report)["unseen"] == 1


@pytest.mark.parametrize(
    "records",
    [
        pytest.param({}, id="not-in-database"),
        pytest.param(
            {NID: NodeRecord(node_id="deadbe01", archived_at=datetime(2026, 1, 1, tzinfo=UTC))},
            id="archived",
        ),
    ],
)
def test_an_unseen_node_without_an_active_record_does_not_degrade(
    records: dict[NodeId, NodeRecord],
) -> None:
    report = build_report(records=records, observations_by_source={}, node_ids=[NID], now=NOW)

    assert report.counts[Availability.UNKNOWN] == 1
    assert report.unseen == 0
    assert report.exit_code() == 0
    assert "last-seen" not in report.summary()


def test_a_database_node_a_source_reports_without_a_last_seen_time_is_unseen() -> None:
    report = build_report(
        records={NID: NodeRecord(node_id="deadbe01")},
        observations_by_source={SOURCE_LORANET: {NID: _obs(SOURCE_LORANET, last_seen=None)}},
        node_ids=[NID],
        now=NOW,
    )

    assert report.nodes[0].sources
    assert report.unseen == 1
    assert report.exit_code() == 7


def test_a_seen_database_node_is_not_unseen() -> None:
    obs = _obs(SOURCE_LORANET, last_seen=NOW - timedelta(minutes=5))
    report = build_report(
        records={NID: NodeRecord(node_id="deadbe01")},
        observations_by_source={SOURCE_LORANET: {NID: obs}},
        node_ids=[NID],
        now=NOW,
    )

    assert report.unseen == 0
    assert report.exit_code() == 0
    assert render.report_to_json_dict(report)["unseen"] == 0


def test_status_report_exit_code_with_source_failure() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        failures=(SourceFailure(source="lorastats", message="boom"),),
    )
    assert report.exit_code() != 0


def test_status_report_degraded_and_exit_code_with_skipped_entries() -> None:
    """Regression test: a mass parse-failure must not look identical to "all clean".

    Without this, a source that runs successfully but silently drops a
    large fraction of its entries is indistinguishable from a report
    where every node genuinely responded -- the operator has no signal
    at all unless they tail WARNING logs.
    """
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        skipped_entries={"loranet": 12},
    )
    assert report.exit_code(fail_on_offline=False) != 0


def test_status_report_summary_text() -> None:
    report = build_report(records={}, observations_by_source={}, node_ids=[], now=NOW)
    assert "0 node(s)" in report.summary()


def test_status_report_summary_mentions_skipped_entries() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        skipped_entries={"loranet": 12, "lorastats": 1},
    )
    summary = report.summary()
    assert "13 unparsable entrie(s)" in summary
    assert "12 from loranet" in summary
    assert "1 from lorastats" in summary


def test_status_report_degraded_and_exit_code_with_field_coercions() -> None:
    """Regression test: a source silently zeroing out one field must be visible too.

    Distinct from skipped_entries: the entry itself parsed fine, only
    one field within it didn't coerce -- without this, a mass field-level
    drop (an upstream schema rename, for example) is invisible.
    """
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        field_coercions={"loranet": 5},
    )
    assert report.exit_code(fail_on_offline=False) != 0


def test_status_report_summary_mentions_field_coercions() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        field_coercions={"loranet": 5, "lorastats": 2},
    )
    summary = report.summary()
    assert "7 uncoercible field(s)" in summary
    assert "5 from loranet" in summary
    assert "2 from lorastats" in summary


def test_status_report_summary_omits_data_as_of_clause_when_empty() -> None:
    report = build_report(records={}, observations_by_source={}, node_ids=[], now=NOW)
    assert "data as of" not in report.summary()


def test_status_report_summary_mentions_data_as_of(local_tz: None) -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        data_as_of={SOURCE_LORANET: NOW - timedelta(minutes=4), SOURCE_LORASTATS: NOW},
    )
    summary = report.summary()
    assert "data as of" in summary
    # NOW is the same local calendar date as itself -- format_local's own
    # same-day shortcut renders both as a bare time-of-day with no zone
    # (correct here: two instants minutes apart on the same day cannot
    # differ in DST regime except across the fall-back transition itself,
    # not exercised by this case).
    assert f"loranet {timefmt.format_local(NOW - timedelta(minutes=4), reference=NOW)}" in summary
    assert f"lorastats {timefmt.format_local(NOW, reference=NOW)}" in summary


def test_status_report_summary_data_as_of_states_each_entrys_own_zone(local_tz: None) -> None:
    """Regression test for Round 35's status-reporting review, Finding 2.

    Each data_as_of entry must state its own zone, not a single shared
    abbreviation derived from generated_at -- a cached entry's fetched_at
    can predate the most recent DST transition, making a header-style
    shared zone wrong for it. Reproduces the review's exact scenario:
    Europe/Warsaw, generated_at after the 2026-10-25 fall-back transition
    (CET), one data_as_of entry from before it (CEST). The old code
    stated "... CET" for this entry -- the wrong zone for the instant it
    actually names.
    """
    generated_at = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
    stale_entry = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)
    report = StatusReport(
        generated_at=generated_at,
        nodes=(),
        thresholds=Thresholds(),
        data_as_of={SOURCE_LORANET: stale_entry},
    )
    summary = report.summary()
    assert "data as of loranet 2026-10-18 14:00:00 CEST" in summary


# ---------------------------------------------------------------------------
# collect_observations.
# ---------------------------------------------------------------------------


class _FailingSource:
    name = "loranet"

    def fetch_nodes(
        self,
        ids,  # noqa: ARG002
        *,
        force_refresh=False,  # noqa: ARG002
    ) -> dict[NodeId, NodeObservation]:
        raise HttpError("boom", url="https://x.invalid")


_OK_SOURCE_DATA_AS_OF = NOW - timedelta(minutes=1)
_PARTIALLY_SKIPPING_SOURCE_DATA_AS_OF = NOW - timedelta(minutes=6)


class _OkSource:
    name = "lorastats"
    last_fetch_skipped = 0
    last_fetch_field_coercions = 0
    last_fetch_data_as_of = _OK_SOURCE_DATA_AS_OF

    def fetch_nodes(
        self,
        ids,  # noqa: ARG002
        *,
        force_refresh=False,  # noqa: ARG002
    ) -> dict[NodeId, NodeObservation]:
        return {NID: _obs("lorastats")}


class _MissingContactSource:
    name = "lorastats"

    def fetch_nodes(
        self,
        ids,  # noqa: ARG002
        *,
        force_refresh=False,  # noqa: ARG002
    ) -> dict[NodeId, NodeObservation]:
        raise MissingContactError()


class _PartiallySkippingSource:
    name = "loranet"
    last_fetch_skipped = 7
    last_fetch_field_coercions = 0
    last_fetch_data_as_of = _PARTIALLY_SKIPPING_SOURCE_DATA_AS_OF

    def fetch_nodes(
        self,
        ids,  # noqa: ARG002
        *,
        force_refresh=False,  # noqa: ARG002
    ) -> dict[NodeId, NodeObservation]:
        return {NID: _obs("loranet")}


def test_collect_observations_tolerates_one_failure() -> None:
    collected = collect_observations([_FailingSource(), _OkSource()], [NID])
    assert "loranet" not in collected.observations
    assert "lorastats" in collected.observations
    assert len(collected.failures) == 1
    assert collected.failures[0].source == "loranet"
    assert collected.skipped_entries == {}
    assert collected.field_coercions == {}
    assert collected.data_as_of == {"lorastats": _OK_SOURCE_DATA_AS_OF}


def test_collect_observations_reports_skipped_entries_for_a_successful_source() -> None:
    """A source that succeeds but skipped entries must be visible, not silently absent."""
    collected = collect_observations([_PartiallySkippingSource(), _OkSource()], [NID])
    assert collected.failures == ()
    assert "loranet" in collected.observations
    assert collected.skipped_entries == {"loranet": 7}
    assert "lorastats" not in collected.skipped_entries
    assert collected.field_coercions == {}
    assert collected.data_as_of == {
        "loranet": _PARTIALLY_SKIPPING_SOURCE_DATA_AS_OF,
        "lorastats": _OK_SOURCE_DATA_AS_OF,
    }


def test_collect_observations_does_not_catch_missing_contact_error() -> None:
    with pytest.raises(MissingContactError):
        collect_observations([_MissingContactSource()], [NID])


def test_collect_observations_error_is_data_source_error_subclass() -> None:
    assert issubclass(HttpError, DataSourceError)


# ---------------------------------------------------------------------------
# build_report purity/determinism.
# ---------------------------------------------------------------------------


def test_build_report_is_pure_and_deterministic() -> None:
    obs = _obs(SOURCE_LORANET, last_seen=NOW)
    report1 = build_report(
        records={}, observations_by_source={SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW
    )
    report2 = build_report(
        records={}, observations_by_source={SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW
    )
    assert render.render_json(report1) == render.render_json(report2)


def test_render_json_escapes_terminal_controls_in_a_database_name() -> None:
    """A stored name's bidi/C1 controls are escaped; non-ASCII text stays literal."""
    name = "Ev\u202eil\x9b Łódź"
    report = build_report(
        records={NID: NodeRecord(node_id="deadbe01", long_name=name)},
        observations_by_source={},
        node_ids=[NID],
        now=NOW,
    )

    text = render.render_json(report)

    assert "\u202e" not in text
    assert "\x9b" not in text
    assert "Łódź" in text
    assert json.loads(text)["nodes"][0]["database"]["long_name"] == name


# ---------------------------------------------------------------------------
# render.
# ---------------------------------------------------------------------------


def test_report_to_json_dict_shape() -> None:
    report = build_report(records={}, observations_by_source={}, node_ids=[], now=NOW)
    payload = render.report_to_json_dict(report)
    assert set(payload) == {
        "generated_at",
        "thresholds",
        "counts",
        "unseen",
        "cache",
        "data_as_of",
        "failures",
        "skipped_entries",
        "field_coercions",
        "nodes",
        "renumber",
    }
    assert payload["generated_at"] == "2026-08-25T12:00:00Z"


def test_report_to_json_dict_data_as_of_stays_utc() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        data_as_of={SOURCE_LORANET: OFFSET_TIMESTAMP},
    )
    payload = render.report_to_json_dict(report)
    assert payload["data_as_of"] == {SOURCE_LORANET: OFFSET_TIMESTAMP_Z}


def test_report_to_json_dict_includes_skipped_entries() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        skipped_entries={"loranet": 12},
    )
    payload = render.report_to_json_dict(report)
    assert payload["skipped_entries"] == {"loranet": 12}


def test_report_to_json_dict_includes_field_coercions() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        field_coercions={"loranet": 5},
    )
    payload = render.report_to_json_dict(report)
    assert payload["field_coercions"] == {"loranet": 5}


def test_build_table_caption_mentions_skipped_entries() -> None:
    obs = _obs(SOURCE_LORANET, last_seen=NOW)
    base_report = build_report(
        records={}, observations_by_source={SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW
    )
    report = StatusReport(
        generated_at=base_report.generated_at,
        nodes=base_report.nodes,
        thresholds=base_report.thresholds,
        skipped_entries={"loranet": 12},
    )
    table = render.build_table(report)
    assert table.caption is not None
    assert "12 entrie(s) could not be parsed" in str(table.caption)


def test_build_table_empty_database_still_shows_a_source_failure(local_tz: None) -> None:
    """Regression test for Round 35's status-reporting review, Finding 3.

    build_table's zero-row early return used to replace the entire
    caption with the bare "No nodes in the database" line, discarding
    the summary/failure/skip/coercion lines the non-empty path always
    gets -- so a degraded, empty run explained nothing on stdout. The
    empty-state line must now be prepended, not substituted.
    """
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        failures=(SourceFailure(source="loranet", message="boom"),),
    )
    table = render.build_table(report)
    assert table.caption is not None
    caption = str(table.caption)
    assert caption.startswith("No nodes in the database")
    assert "loranet: boom" in caption


def test_render_console_prints_no_header_row_over_no_nodes() -> None:
    report = StatusReport(
        generated_at=NOW,
        nodes=(),
        thresholds=Thresholds(),
        failures=(SourceFailure(source="loranet", message="boom"),),
    )
    buf = io.StringIO()

    render.render_console(report, console=Console(file=buf, no_color=True, width=80))

    lines = buf.getvalue().splitlines()
    assert lines[0] == "No nodes in the database"
    assert lines[-1] == "loranet: boom"
    assert len(lines) == 3


def test_build_table_all_archived_database_names_the_archived_count(local_tz: None) -> None:
    """Regression test for Round 35's status-reporting review, Finding 3.

    "No nodes in the database" is false when the database holds only
    archived nodes -- run_status excludes them from the default report,
    but the database is not empty.
    """
    report = StatusReport(generated_at=NOW, nodes=(), thresholds=Thresholds(), archived_count=3)
    table = render.build_table(report)
    assert table.caption is not None
    assert str(table.caption).startswith("No active nodes (3 archived)")


def test_build_table_caption_mentions_field_coercions() -> None:
    obs = _obs(SOURCE_LORANET, last_seen=NOW)
    base_report = build_report(
        records={}, observations_by_source={SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW
    )
    report = StatusReport(
        generated_at=base_report.generated_at,
        nodes=base_report.nodes,
        thresholds=base_report.thresholds,
        field_coercions={"loranet": 5},
    )
    table = render.build_table(report)
    assert table.caption is not None
    assert "5 field(s) could not be coerced" in str(table.caption)


@pytest.mark.parametrize(
    ("level", "expected"),
    [(101, "powered"), (100, "100%"), (1, "1%"), (0, "-"), (-5, "-"), (None, "-")],
)
def test_battery_cell_renders_a_level_above_100_as_powered(
    level: int | None, expected: str
) -> None:
    """Meshtastic reports 101 for a node on external power; 0 or less is no reading."""
    assert render._battery_cell(level) == expected


def test_timestamp_cell_bare_when_it_matches_the_reference_zone(local_tz: None) -> None:
    """A row sharing the header's (reference's) zone stays bare -- the header already states it."""
    assert (
        render._timestamp_cell(OFFSET_TIMESTAMP, reference=NOW) == OFFSET_TIMESTAMP_WARSAW_NO_ZONE
    )
    assert render._timestamp_cell(None, reference=NOW) == "-"


def test_timestamp_cell_states_its_own_zone_when_it_differs_from_the_reference(
    local_tz: None,
) -> None:
    """Regression test for Round 35's status-reporting review, Finding 1.

    A row whose own zone differs from the header's -- a long-offline
    node whose last_seen predates the most recent DST transition -- must
    state its own zone explicitly rather than silently inherit a header
    claim that is wrong for it.
    """
    generated_after_fallback = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)  # CET
    assert render._timestamp_cell(OFFSET_TIMESTAMP, reference=generated_after_fallback) == (
        OFFSET_TIMESTAMP_WARSAW  # OFFSET_TIMESTAMP is August -> CEST, differs from CET
    )


def test_build_table_timestamp_column_bare_when_row_matches_header_zone(local_tz: None) -> None:
    obs = _obs(SOURCE_LORANET, last_seen=OFFSET_TIMESTAMP)
    report = build_report(
        records={}, observations_by_source={SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW
    )
    table = render.build_table(report)
    timestamp_column = table.columns[7]
    assert [str(cell) for cell in timestamp_column.cells] == [OFFSET_TIMESTAMP_WARSAW_NO_ZONE]


def test_build_table_timestamp_header_names_the_local_zone(local_tz: None) -> None:
    obs = _obs(SOURCE_LORANET, last_seen=OFFSET_TIMESTAMP)
    report = build_report(
        records={}, observations_by_source={SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW
    )
    table = render.build_table(report)
    assert str(table.columns[7].header) == "Timestamp (CEST)"


def test_timestamp_cell_disambiguates_the_repeated_dst_fallback_hour(local_tz: None) -> None:
    """Regression test for Round 35's status-reporting review, Finding 1(b).

    Europe/Warsaw's 2026 fall-back transition is 2026-10-25 01:00 UTC
    (03:00 CEST -> 02:00 CET). Two instants an hour apart, straddling
    that transition, both render the same wall-clock "02:30:00" -- they
    must still be told apart: whichever one differs from the header's
    (the report's generated_at) zone states its own explicitly, while
    the one that matches stays bare (implicitly the header's zone).
    """
    before_transition = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST
    after_transition = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET
    generated_at = after_transition  # report generated right after the fall-back, CET

    rendered_before = render._timestamp_cell(before_transition, reference=generated_at)
    rendered_after = render._timestamp_cell(after_transition, reference=generated_at)

    assert rendered_before != rendered_after
    assert rendered_before.endswith("CEST")
    assert rendered_after == "2026-10-25 02:30:00"  # matches the header's CET, stays bare


@pytest.mark.parametrize(
    ("age", "expected"),
    [
        (None, "grey50"),
        (timedelta(0), "green"),
        (timedelta(hours=24), "green"),
        (timedelta(hours=24, seconds=1), "yellow"),
        (timedelta(days=2), "yellow"),
        (timedelta(days=2, seconds=1), "dark_orange"),
        (timedelta(days=7), "dark_orange"),
        (timedelta(days=7, seconds=1), "red"),
    ],
    ids=["never", "now", "24h", "just-over-24h", "2d", "just-over-2d", "7d", "just-over-7d"],
)
def test_age_style_colors_by_how_long_ago_the_node_was_seen(
    age: timedelta | None, expected: str
) -> None:
    assert render.age_style(age) == expected


def test_build_table_colors_the_last_seen_cells_by_age_not_the_row(local_tz: None) -> None:
    ages = {
        NodeId.from_hex("deadbe01"): timedelta(hours=3),
        NodeId.from_hex("deadbe02"): timedelta(hours=30),
        NodeId.from_hex("deadbe03"): timedelta(days=4),
        NodeId.from_hex("deadbe04"): timedelta(days=9),
    }
    observations = {nid: _obs(SOURCE_LORANET, last_seen=NOW - age) for nid, age in ages.items()}
    report = build_report(
        records={},
        observations_by_source={SOURCE_LORANET: observations},
        node_ids=list(ages),
        now=NOW,
    )
    table = render.build_table(report)
    columns = {str(column.header): list(column.cells) for column in table.columns}
    expected = ["green", "yellow", "dark_orange", "red"]
    assert [str(cell.style) for cell in columns["Last seen"]] == expected
    assert [str(cell.style) for cell in columns["Timestamp (CEST)"]] == expected
    assert [row.style for row in table.rows] == [None] * 4


def test_build_table_returns_expected_columns(local_tz: None) -> None:
    obs = _obs(SOURCE_LORANET, last_seen=NOW)
    report = build_report(
        records={}, observations_by_source={SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW
    )
    table = render.build_table(report)
    headers = [str(col.header) for col in table.columns]
    assert headers == [
        "Node",
        "Short",
        "Long",
        "Mgmt",
        "Status",
        "Last seen",
        "Every",
        "Timestamp (CEST)",
        "Metrics",
        "Batt",
        "Volt",
        "ChUtil",
        "AirTx",
        "Seen By\n1d/7d/30d",
        "Uptime",
    ]


@pytest.mark.parametrize(
    ("payload", "expected_escape"),
    [
        ("X\x1b]52;c;cm0K\x1b\\\x1b[1A", "\\x1b"),
        ("X\x9b31m", "\\x9b"),
    ],
    ids=["esc_osc_sequence", "c1_csi_sequence"],
)
def test_render_console_escapes_terminal_control_sequences_in_long_name(
    payload: str, expected_escape: str
) -> None:
    """Regression test for Round 37's terminal-escape-injection fix (S6).

    A loranet ``longName`` carrying raw control bytes must never reach
    the printed console output unescaped, regardless of whether it
    arrives as a multi-byte ESC sequence or a single-byte C1 control.
    """
    obs = _obs(SOURCE_LORANET, long_name=payload, last_seen=NOW)
    report = build_report(
        records={}, observations_by_source={SOURCE_LORANET: {NID: obs}}, node_ids=[NID], now=NOW
    )
    buf = io.StringIO()
    render.render_console(report, console=Console(file=buf, no_color=True, width=200))
    output = buf.getvalue()
    assert "\x1b" not in output
    assert "\x9b" not in output
    assert expected_escape in output


def test_merged_node_names_the_lorastats_region_it_was_found_in() -> None:
    merged = merge_observations(
        NID,
        [_obs(SOURCE_LORANET, region="EU_868"), _obs(SOURCE_LORASTATS, region_queried="Zachód")],
        now=NOW,
    )
    assert (merged.lorastats_region, merged.region) == ("Zachód", "EU_868")
    assert merged.to_json_dict()["lorastats_region"] == "Zachód"


def test_merged_node_without_a_lorastats_observation_has_no_lorastats_region() -> None:
    merged = merge_observations(NID, [_obs(SOURCE_LORANET)], now=NOW)
    assert merged.to_json_dict()["lorastats_region"] is None


def test_a_renumber_hint_escapes_a_short_name_from_the_database() -> None:
    """rs87 T3: the hint names the node by its short name, which the console must escape."""
    from meshprovision.network.keycheck import KeyMove

    old = NodeId.from_hex("cfa44f18")
    node = MergedNode(node_id=old, availability=Availability.ONLINE, short_name="D\x1b]0;x\x07")
    report = StatusReport(
        generated_at=NOW,
        nodes=(node,),
        thresholds=Thresholds(),
        renumber=(KeyMove(old.hex, "08513d05", True, NOW.timestamp(), ("PL",)),),
    )
    buf = io.StringIO()

    render.render_console(report, console=Console(file=buf, no_color=True, width=200))

    output = buf.getvalue()
    assert "\x1b" not in output
    assert "\x07" not in output
    assert "now !08513d05 on firmware 2.8" in output

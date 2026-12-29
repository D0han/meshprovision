"""``mesh network``'s orchestration: our nodes from the database, exit codes."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meshprovision.crypto.redact import fingerprint
from meshprovision.datasources.loranet import LoranetSource
from meshprovision.datasources.models import NodeObservation
from meshprovision.db import ods_write
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ref_for
from meshprovision.health.history import DAY_SECONDS
from meshprovision.network import report as report_module
from meshprovision.network.keys import (
    FindingKind,
    FleetKey,
    KeyFinding,
    KeyScan,
    KeySeen,
    Severity,
)
from meshprovision.network.refresh import NetworkRefresh, RegionFailure
from meshprovision.network.report import (
    FleetNode,
    LoranetView,
    NetworkReport,
    RegionReport,
    load_fleet,
    loranet_ids,
)
from meshprovision.network.resolve import Confidence, Resolution
from meshprovision.nodeid import NodeId
from tests.unit.network_fixtures import NOW

pytestmark = pytest.mark.unit

_KEY = hashlib.sha256(b"ours").digest()


def test_the_fleet_is_every_active_node_with_its_key_digest(empty_ods: Path) -> None:
    ods_write.write_database(
        empty_ods,
        nodes=[
            NodeRecord(node_id="ab1a2b57", short_name="A", long_name="Alpha").to_row(),
            NodeRecord(node_id="979ed146", short_name="B", long_name="Bravo").to_row(),
            NodeRecord(
                node_id="11111111",
                short_name="Gone",
                long_name="Gone",
                archived_at=datetime(2026, 1, 1, tzinfo=UTC),
            ).to_row(),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for("ab1a2b57", KeyType.ADMIN_PUBLIC),
                owner_node_id="ab1a2b57",
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(_KEY).decode(),
            ).to_row()
        ],
        backup=False,
    )

    fleet = load_fleet(empty_ods)

    assert fleet == (
        FleetNode("ab1a2b57", "A", FleetKey("ab1a2b57", fingerprint(_KEY, chars=16))),
        FleetNode("979ed146", "B", FleetKey("979ed146")),
    )


def _scan(*, critical_ours: bool = False) -> KeyScan:
    findings = (
        (KeyFinding(FindingKind.CLONE, Severity.CRITICAL, "sha256:" + "0" * 16, ("a",), True),)
        if critical_ours
        else ()
    )
    return KeyScan(seen=(), findings=findings, fleet_seen=(), derived=())


def _report(
    *fetched: float | None, failures: int = 0, critical_ours: bool = False
) -> NetworkReport:
    regions = tuple(
        RegionReport(f"R{i}", when, _scan(critical_ours=critical_ours))
        for i, when in enumerate(fetched)
    )
    refresh = NetworkRefresh(failures=tuple(RegionFailure("R0", "down") for _ in range(failures)))
    return NetworkReport(NOW, 1, (), regions, refresh)


@pytest.mark.parametrize(
    ("report", "crypto", "code"),
    [
        pytest.param(_report(None, None, failures=1), False, 3, id="no-data-anywhere"),
        pytest.param(_report(None, None, critical_ours=True), True, 3, id="no-data-beats-crypto"),
        pytest.param(_report(None, NOW, failures=1, critical_ours=True), True, 6, id="crypto"),
        pytest.param(_report(None, NOW, failures=1), False, 7, id="degraded"),
        pytest.param(_report(NOW), False, 0, id="ok"),
    ],
)
def test_exit_codes(report: NetworkReport, crypto: bool, code: int) -> None:
    assert report.keys_critical is crypto
    assert report.exit_code(crypto=report.keys_critical) == code


def test_a_critical_key_in_a_later_region_alone_exits_6() -> None:
    regions = (
        RegionReport("R0", NOW, _scan()),
        RegionReport("R1", NOW, _scan(critical_ours=True)),
    )
    report = NetworkReport(NOW, 1, (), regions, NetworkRefresh())

    assert report.keys_critical is True
    assert report.exit_code(crypto=report.keys_critical) == 6


def test_without_fetching_nothing_failed() -> None:
    report = NetworkReport(NOW, 1, (), (RegionReport("R", NOW, _scan()),), None)

    assert report.exit_code() == 0
    assert report.start == NOW - 24 * 3600


@pytest.mark.parametrize(
    ("loranet", "code"),
    [
        pytest.param(None, 0, id="not-wanted"),
        pytest.param(LoranetView(asked=False), 0, id="not-asked"),
        pytest.param(LoranetView(asked=True), 0, id="answered"),
        pytest.param(LoranetView(asked=True, error="HTTP 500"), 7, id="failed"),
    ],
)
def test_a_loranet_failure_degrades_the_exit_code(loranet: LoranetView | None, code: int) -> None:
    report = NetworkReport(NOW, 1, (), (RegionReport("R", NOW, _scan()),), None, loranet)

    assert report.exit_code() == code


def test_no_data_still_beats_a_loranet_failure() -> None:
    report = NetworkReport(
        NOW, 1, (), (RegionReport("R", None, _scan()),), None, LoranetView(True, error="x")
    )

    assert report.exit_code() == 3


@pytest.mark.parametrize(
    ("view", "usable"),
    [
        (LoranetView(asked=False), False),
        (LoranetView(asked=True, error="down"), False),
        (LoranetView(asked=True), True),
    ],
)
def test_loranet_observations_are_usable_only_when_it_answered(
    view: LoranetView, usable: bool
) -> None:
    assert (view.usable is not None) is usable


def test_loranet_is_asked_about_every_resolved_relay_node_of_every_region() -> None:
    first = RegionReport(
        "A",
        NOW,
        _scan(),
        resolutions={
            0x61: Resolution(0x61, Confidence.HIGH, "c0ffee61"),
            0xE4: Resolution(0xE4, Confidence.AMBIGUOUS, None),
        },
    )
    second = RegionReport(
        "B", NOW, _scan(), resolutions={1: Resolution(1, Confidence.MEDIUM, "aa000001")}
    )

    assert loranet_ids((first, second)) == {
        NodeId.from_hex("c0ffee61"),
        NodeId.from_hex("aa000001"),
    }


def test_the_keys_json_carries_the_crypto_exit_code() -> None:
    """The JSON must say 6 when the process exits 6."""
    from meshprovision.network.render import keys_to_json_dict

    assert keys_to_json_dict(_report(NOW, critical_ours=True))["exit_code"] == 6
    assert keys_to_json_dict(_report(NOW))["exit_code"] == 0


def test_an_id_left_behind_was_heard_with_our_key_in_no_region_after_the_move() -> None:
    """r89-check C2: the last sighting of any region counts, of our key only."""
    ours, other = "sha256:" + "a" * 16, "sha256:" + "b" * 16
    day = 1_800_000_000.0 // DAY_SECONDS * DAY_SECONDS
    until = datetime.fromtimestamp(day, tz=UTC).strftime("%Y-%m-%d")
    ends = day + DAY_SECONDS - 1

    def region(name: str, *seen: KeySeen) -> RegionReport:
        return RegionReport(name, day, KeyScan(seen, (), (), ()))

    def heard(digest: str, last: float) -> KeySeen:
        return KeySeen("0000000b", digest, day, last, ())

    member = FleetNode("0000000a", "A", FleetKey("0000000a", ours), former=(("0000000b", until),))

    def left(*regions: RegionReport) -> dict[tuple[str, str], str]:
        return dict(NetworkReport(day, 30, (member,), regions).left_behind)

    before = region("PL", heard(ours, ends), heard(other, ends + 1))
    assert left(before) == {("0000000a", "0000000b"): until}
    assert left(before, region("DE", heard(ours, ends + 1))) == {}
    assert left(region("DE", heard(ours, ends + 1)), before) == {}
    assert left(region("PL", heard(other, ends))) == {}


def test_our_nodes_come_from_the_same_dump_and_are_not_among_the_named_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[frozenset[NodeId]] = []

    def _fetch(_: LoranetSource, ids: frozenset[NodeId]) -> dict[NodeId, NodeObservation]:
        asked.append(ids)
        now = datetime.now(tz=UTC)
        return {n: NodeObservation(node_id=n, source="loranet", observed_at=now) for n in ids}

    monkeypatch.setattr(LoranetSource, "fetch_nodes", _fetch)
    relay = RegionReport(
        "A", NOW, _scan(), resolutions={0x61: Resolution(0x61, Confidence.HIGH, "c0ffee61")}
    )
    ours = FleetNode("deadbe01", "Hill", FleetKey("deadbe01", None))

    view = report_module._loranet(object(), (relay,), (ours,), neighbors=False)  # type: ignore[arg-type]

    assert asked == [{NodeId.from_hex("c0ffee61"), NodeId.from_hex("deadbe01")}]
    assert list(view.nodes) == ["c0ffee61"]
    assert [found.node_id.hex for found in view.ours] == ["deadbe01"]

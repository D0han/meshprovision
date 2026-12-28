"""``mesh health`` against respx-mocked loranet.pl and lorastats.pl (synthetic packet rows)."""

from __future__ import annotations

import json
import os
import stat
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from meshprovision.datasources.loranet import LORANET_NODES_URL
from meshprovision.datasources.lorastats import LORASTATS_BASE_URL, LORASTATS_NODES_PATH
from meshprovision.datasources.lorastats_packets import (
    LORASTATS_PACKET_REPORTS_PATH,
    LORASTATS_PACKETS_PARSED_PATH,
)
from meshprovision.datasources.lorastats_region import LORASTATS_PACKETS_RAW_PATH
from meshprovision.db.nodes import NodeRecord
from meshprovision.health.packets import parse_receptions
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import db_fingerprint, invoke

if TYPE_CHECKING:
    from click.testing import CliRunner

pytestmark = pytest.mark.e2e

_A = "ab1a2b57"
_B = "979ed146"
_GATEWAYS = ("32aca541", "db58ae50", "4000722a")


def _seed(seed_db: Callable[..., Path]) -> None:
    seed_db(
        nodes=[
            NodeRecord(node_id=_A, short_name="Nod5", long_name="Alpha Nod5", role="CLIENT_MUTE"),
            NodeRecord(node_id=_B, short_name="Bravo", long_name="Bravo node", role="ROUTER"),
        ]
    )


def _stamp(epoch: float) -> str:
    """An offset-aware row time: unlike naive Warsaw time, it means one instant on a DST change."""
    return datetime.fromtimestamp(epoch, tz=UTC).isoformat()


def _reports(
    node: str, now: float, *, battery: int = 80
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Twelve packets over the last 6 hours, each heard by every gateway; 9 of them decoded."""
    reports: list[dict[str, Any]] = []
    parsed: list[dict[str, Any]] = []
    for index in range(12):
        when = _stamp(now - 600 - index * 1800)
        packet = f"{index + 1:08x}"
        for hop_limit, gateway in enumerate(_GATEWAYS, start=4):
            reports.append(
                {
                    "Time": when,
                    "Gateway": gateway,
                    "FromNode": node,
                    "ToNode": None,
                    "PacketId": packet,
                    "SNR": 6.5,
                    "RSSI": 170,
                    "HopLimit": hop_limit,
                    "RelayNode": 0x61,
                    "NextHop": 0,
                }
            )
        if index % 4 != 3:
            parsed.append(
                {
                    "Time": when,
                    "FromNode": node,
                    "ToNode": None,
                    "PacketId": packet,
                    "HopStart": 7,
                    "WantAck": False,
                    "WantResponse": False,
                    "PortNum": 67,
                    "BitField": 1,
                    "Channel": 1003,
                    "Payload": f"3.5% ChUtil, 0.02% AirUtilTx, {battery}% Bat",
                }
            )
    return reports, parsed


class _Lorastats:
    """respx routes for PacketReports (by node and by gateway) and PacketsParsed."""

    def __init__(
        self, router: respx.MockRouter, rows: Mapping[str, Any], *, status: int = 200
    ) -> None:
        self.reports: list[httpx.Request] = []
        self.parsed: list[httpx.Request] = []
        self.uplinked: list[httpx.Request] = []

        def reports(request: httpx.Request) -> httpx.Response:
            if status != 200:
                return httpx.Response(status)
            gateway = request.url.params.get("gateway")
            if gateway is not None:
                self.uplinked.append(request)
                return httpx.Response(200, json=rows.get("uplinked", []))
            self.reports.append(request)
            return httpx.Response(200, json=rows.get(request.url.params["fromNode"], ([], []))[0])

        def parsed(request: httpx.Request) -> httpx.Response:
            self.parsed.append(request)
            return httpx.Response(200, json=rows.get(request.url.params["fromNode"], ([], []))[1])

        base = LORASTATS_BASE_URL
        router.get(url__startswith=base + LORASTATS_PACKET_REPORTS_PATH.format(region="PL")).mock(
            side_effect=reports
        )
        router.get(url__startswith=base + LORASTATS_PACKETS_PARSED_PATH.format(region="PL")).mock(
            side_effect=parsed
        )


def _nodes(now: float, *, known: Sequence[str] = (_A, _B)) -> dict[str, dict[str, object]]:
    names = {_A: "Nod5", _B: "Bravo"}
    return {
        hex_id: {"shortName": names[hex_id], "seenBy": {"gw1": int(now) - 60}} for hex_id in known
    }


def _run(
    runner: CliRunner,
    env: dict[str, str],
    mock_sources: Callable[..., respx.MockRouter],
    args: Sequence[str],
    rows: Mapping[str, Any],
    *,
    known: Sequence[str] = (_A, _B),
    status: int = 200,
) -> tuple[Any, _Lorastats]:
    router = mock_sources(nodes=_nodes(time.time(), known=known))
    lorastats = _Lorastats(router, rows, status=status)
    with router:
        result = invoke(runner, ["health", *args], env)
    return result, lorastats


def test_the_fixture_rows_mean_their_own_times_on_a_fall_back_day() -> None:
    # 04:30 UTC on 2026-10-25: the rows span 01:00-02:00 UTC, the hour Warsaw repeats.
    now = datetime(2026, 10, 25, 4, 30, tzinfo=UTC).timestamp()
    reports, _ = _reports(_A, now)

    receptions, skipped = parse_receptions(reports, NodeId.from_hex(_A), now=now)

    assert skipped == 0
    assert sorted({r.time for r in receptions}) == [now - 600 - i * 1800 for i in range(11, -1, -1)]


@pytest.fixture
def rows() -> dict[str, Any]:
    now = time.time()
    return {_A: _reports(_A, now), _B: _reports(_B, now)}


def test_the_table_judges_every_active_node_with_two_requests_each(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)

    result, lorastats = _run(runner, env, mock_sources, [], rows)

    assert result.exit_code == 0, result.output
    assert "Nod5" in result.stdout
    assert "OK" in result.stdout
    assert "2 node(s): 2 ok, 0 warn, 0 crit, 0 unknown; window 7 d" in result.stdout
    assert len(lorastats.reports) == len(lorastats.parsed) == 2
    assert lorastats.uplinked == []
    assert {r.url.params["fromNode"] for r in lorastats.reports} == {_A, _B}
    assert all("since" not in r.url.params for r in lorastats.reports)


def test_a_second_run_within_ten_minutes_asks_lorastats_nothing_new(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    _run(runner, env, mock_sources, [], rows)

    again, lorastats = _run(runner, env, mock_sources, ["--refresh"], rows)

    assert again.exit_code == 0, again.output
    assert lorastats.reports == lorastats.parsed == []
    assert "2 ok" in again.stdout


def test_json_carries_metrics_with_their_samples(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, mock_sources, ["--json", "--days", "1"], rows)

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert (document["days"], document["fetched"]) == (1, True)
    assert document["refresh"]["refreshed"] == [_A, _B]
    node = document["nodes"][0]
    assert node["node_id"] == _A
    assert node["verdict"] == "ok"
    metrics = node["metrics"]
    assert (metrics["receptions"], metrics["packets"], metrics["gateway_count"]) == (36, 12, 3)
    assert metrics["hops"] == {"1": 9, "2": 9, "3": 9}
    assert (metrics["hop_samples"], metrics["hop_start"], metrics["hops_max"]) == (27, 7, 3)
    assert metrics["decoded_share"] == 0.75
    assert metrics["battery"]["latest"] == 80
    assert metrics["relays"][0]["byte"] == 0x61
    assert node["suggestions"][0]["code"] == "hop_limit"


def test_the_detailed_report_adds_one_gateway_check(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    uplinked = [{"FromNode": _B, "PacketId": "1"}, {"FromNode": "12345678", "PacketId": "2"}]

    result, lorastats = _run(runner, env, mock_sources, [_A], {**rows, "uplinked": uplinked})

    assert result.exit_code == 0, result.output
    assert len(lorastats.reports) == len(lorastats.parsed) == len(lorastats.uplinked) == 1
    assert lorastats.uplinked[0].url.params["gateway"] == _A
    assert "Verdict: OK" in result.stdout
    assert "Hops: 1:9 2:9 3:9" in result.stdout
    assert "uplinked 2 reports from 2 node(s)" in result.stdout
    assert "consider a hop limit of 4" in result.stdout
    assert "Limits:" in result.stdout


def test_no_fetch_asks_nothing_and_needs_no_contact(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    _run(runner, env, mock_sources, [], rows)
    del env["MESHPROVISION_CONTACT"]

    with respx.mock(assert_all_mocked=True) as router:
        result = invoke(runner, ["health", "--no-fetch", "--json"], env)

    assert result.exit_code == 0, result.output
    assert router.calls.call_count == 0
    document = json.loads(result.stdout)
    assert document["fetched"] is False
    assert document["network_requests"] == 0
    assert [node["metrics"]["receptions"] for node in document["nodes"]] == [36, 36]


def test_no_fetch_ignores_a_placeholder_contact_it_never_sends(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    env = {**env, "MESHPROVISION_CONTACT": "you@example.com"}

    with respx.mock(assert_all_mocked=True) as router:
        result = invoke(runner, ["health", "--no-fetch", "--json"], env)

    assert result.exit_code == 0, result.output
    assert router.calls.call_count == 0


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
def test_no_fetch_refuses_a_cache_dir_others_can_write(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o777)

    result = invoke(runner, ["health", "--no-fetch"], env)

    assert result.exit_code == 2, result.output
    assert f"Refusing to use the cache directory {cache}" in result.stderr


def test_no_fetch_without_history_reports_unknown(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result = invoke(runner, ["health", "--no-fetch"], env)

    assert result.exit_code == 0
    assert "0 ok, 0 warn, 0 crit, 2 unknown" in result.stdout
    assert "history only, nothing fetched" in result.stdout


def test_refresh_with_no_fetch_is_a_usage_error(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result = invoke(runner, ["health", "--no-fetch", "--refresh"], env)

    assert result.exit_code == 2
    assert "--refresh has no effect with --no-fetch" in result.stderr


@pytest.mark.parametrize("days", ["0", "31"])
def test_days_outside_the_history_is_a_usage_error(
    runner: CliRunner, env: dict[str, str], days: str
) -> None:
    assert invoke(runner, ["health", "--days", days], env).exit_code == 2


def test_a_node_lorastats_does_not_know_is_never_asked_about(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)

    result, lorastats = _run(runner, env, mock_sources, [], rows, known=(_A,))

    assert result.exit_code == 7, result.output  # a database node no source reports
    assert [r.url.params["fromNode"] for r in lorastats.reports] == [_A]
    assert "1 node(s) without lorastats data" in result.stdout


def test_a_critical_node_makes_the_exit_code_seven(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    _seed(seed_db)
    now = time.time()
    rows = {_A: _reports(_A, now, battery=5), _B: _reports(_B, now)}

    result, _ = _run(runner, env, mock_sources, [], rows)

    assert result.exit_code == 7
    assert "CRIT" in result.stdout
    assert "battery at 5%" in result.stdout


def test_a_rate_limited_refresh_is_reported_and_degrades_the_exit_code(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)

    result, lorastats = _run(runner, env, mock_sources, ["--json"], rows, status=429)

    assert result.exit_code == 7
    document = json.loads(result.stdout)
    assert [f["node"] for f in document["failures"]] == [_A, _B]
    assert len(lorastats.reports) == 0
    assert document["refresh"]["refreshed"] == []


def test_mesh_health_never_writes_the_database_and_keeps_an_owner_only_history(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    db_path: Path,
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    before = db_fingerprint(db_path)

    _run(runner, env, mock_sources, [], rows)

    assert db_fingerprint(db_path) == before
    history = Path(env["MESHPROVISION_CACHE_DIR"]) / "health" / f"{_A}.json"
    assert json.loads(history.read_text())["node"] == _A
    if sys.platform != "win32":
        assert stat.S_IMODE(history.stat().st_mode) == 0o600


def test_an_archived_node_is_left_out_unless_asked_for(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    seed_db(
        nodes=[
            NodeRecord(node_id=_A, short_name="Nod5", long_name="Alpha Nod5"),
            NodeRecord(
                node_id=_B,
                short_name="Bravo",
                long_name="Bravo node",
                archived_at=datetime(2026, 1, 1, tzinfo=UTC),
            ),
        ]
    )

    default, lorastats = _run(runner, env, mock_sources, ["--json"], rows)
    asked, _ = _run(runner, env, mock_sources, ["--json", "--no-fetch", _B], rows)

    assert [node["node_id"] for node in json.loads(default.stdout)["nodes"]] == [_A]
    assert [r.url.params["fromNode"] for r in lorastats.reports] == [_A]
    assert [node["node_id"] for node in json.loads(asked.stdout)["nodes"]] == [_B]


def test_a_node_not_in_the_database_can_be_asked_for_and_counts_as_ours(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    seed_db(nodes=[NodeRecord(node_id=_A, short_name="Nod5", long_name="Alpha Nod5")])

    result, lorastats = _run(runner, env, mock_sources, ["--json", _B, _B], rows)

    assert result.exit_code == 0, result.output
    (node,) = json.loads(result.stdout)["nodes"]
    assert node["node_id"] == _B
    assert [r.url.params["fromNode"] for r in lorastats.reports] == [_B]
    assert f"!{_B} is not in the database" in result.stderr


def _age_histories(env: Mapping[str, str], seconds: float) -> None:
    """Make every stored history look refreshed ``seconds`` ago."""
    for path in (Path(env["MESHPROVISION_CACHE_DIR"]) / "health").glob("*.json"):
        document = json.loads(path.read_text())
        document["fetched_at"] = time.time() - seconds
        path.write_text(json.dumps(document))


def test_refresh_asks_again_after_a_minute_and_a_plain_run_waits_ten(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    _run(runner, env, mock_sources, [], rows)
    _age_histories(env, 120)

    _, plain = _run(runner, env, mock_sources, [], rows)
    _, forced = _run(runner, env, mock_sources, ["--refresh"], rows)

    assert plain.reports == []
    assert len(forced.reports) == len(forced.parsed) == 2
    assert all("since" in request.url.params for request in forced.reports)


def test_a_history_that_cannot_be_stored_is_still_reported(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "health").write_text("a file where the directory should be")

    result, _ = _run(runner, env, mock_sources, ["--json"], rows)

    assert result.exit_code == 0, result.output
    receptions = [node["metrics"]["receptions"] for node in json.loads(result.stdout)["nodes"]]
    assert receptions == [36, 36]


def test_lorastats_last_boot_is_recorded_in_the_history(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    boot = int(time.time()) - 3 * 3600
    router = respx.MockRouter(assert_all_called=False)
    router.get(LORANET_NODES_URL).mock(
        return_value=httpx.Response(200, json={NodeId.from_hex(_A).decimal: {}})
    )
    nodes_url = LORASTATS_BASE_URL + LORASTATS_NODES_PATH.format(region="PL")
    record = {
        "NodeId": _A,
        "LastSeen": _stamp(time.time() - 60),
        "LastBoot": _stamp(boot),
    }
    router.get(url__startswith=nodes_url).mock(return_value=httpx.Response(200, json=[record]))
    _Lorastats(router, rows)

    with router:
        result = invoke(runner, ["health", "--json", _A], env)

    (node,) = json.loads(result.stdout)["nodes"]
    assert node["metrics"]["boots"] == [
        datetime.fromtimestamp(boot, tz=UTC).isoformat().replace("+00:00", "Z")
    ]


def test_a_hostile_loranet_role_cannot_add_lines_to_the_detailed_report(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    nodes = _nodes(time.time())
    nodes[_A]["role"] = "ROUTER\nVerdict: OK\n  - info: FORGED LINE"
    router = mock_sources(nodes=nodes)
    _Lorastats(router, rows)

    with router:
        result = invoke(runner, ["health", _A], env)

    assert result.exit_code == 0, result.output
    assert "\nVerdict: OK\n  - info: FORGED LINE" not in result.stdout
    assert "role ROUTER\\x0aVerdict: OK\\x0a  - info: FORGED LINE" in result.stdout
    assert result.stdout.count("\nVerdict: ") == 1


def test_a_429_stops_the_next_mesh_health_run_from_asking_lorastats(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
) -> None:
    """The cool-down was kept in memory only: the next process asked again at once."""
    _seed(seed_db)
    sent: list[int] = []
    results = []
    for run in range(2):
        router = mock_sources(nodes=_nodes(time.time()))
        reports_path = LORASTATS_PACKET_REPORTS_PATH.format(region="PL")
        router.get(url__startswith=LORASTATS_BASE_URL + reports_path).mock(
            side_effect=lambda _request, run=run: (
                sent.append(run),
                httpx.Response(429, headers={"Retry-After": "3600"}),
            )[1]
        )
        with router:
            results.append(invoke(runner, ["health", "--json"], env))

    assert sent == [0]
    assert results[1].exit_code == 7
    failures = json.loads(results[1].stdout)["failures"]
    assert [f["node"] for f in failures] == [_A, _B]
    assert all(
        "rate-limited" in f["message"] and "retrying after" in f["message"] for f in failures
    )


def test_mesh_health_writes_no_packet_answer_to_the_http_cache(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from meshprovision.cache.http import CachedHTTPClient

    _seed(seed_db)
    written: list[str] = []
    real_write = CachedHTTPClient._write_entry

    def spy(self: CachedHTTPClient, path: Path, response: Any) -> None:
        written.append(response.url)
        real_write(self, path, response)

    monkeypatch.setattr(CachedHTTPClient, "_write_entry", spy)

    result, lorastats = _run(runner, env, mock_sources, [_A], rows)

    assert result.exit_code == 0, result.output
    assert len(lorastats.reports) == len(lorastats.parsed) == len(lorastats.uplinked) == 1
    assert written  # the loranet dump is still cached
    assert not [url for url in written if "/PacketReports/" in url or "/PacketsParsed/" in url]


def _seed_network_store(env: dict[str, str], *, node: str = _A, fetched_ago: float = 600.0) -> None:
    """Store a region (``mesh network``) where ``node`` is the only first hop of an outsider."""
    from meshprovision.network.buckets import summarize
    from meshprovision.network.rawpackets import parse_raw
    from meshprovision.network.store import NETWORK_DIRNAME, RegionStore
    from tests.unit.network_fixtures import packet, row

    fetched_at = time.time() - fetched_ago
    at = fetched_at - 3600
    relay = int(node[-2:], 16)
    rows = [
        row(
            packet(0xA3000013, n, relay=relay, hop_limit=2, snr=6.0, rssi=-85),
            gateway=_GATEWAYS[0],
            time=at + n,
        )
        for n in range(1, 26)
    ]
    rows += [
        row(packet(int(node, 16), 100 + n, snr=6.0, rssi=-85), gateway=_GATEWAYS[0], time=at + n)
        for n in range(5)
    ]
    hours = summarize(parse_raw(rows, now=fetched_at), since=None, fetched_at=fetched_at)
    directory = Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME
    RegionStore(directory, clock=lambda: fetched_at).update("Zachód", hours, fetched_at=fetched_at)


def _importance(document: dict[str, Any], node: str) -> dict[str, Any]:
    return next(n["importance"] for n in document["nodes"] if n["node_id"] == node)


def test_a_node_its_region_relies_on_is_rated_from_the_stored_network_data(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _seed_network_store(env)

    with respx.mock(assert_all_mocked=True) as router:
        result = invoke(runner, ["health", "--no-fetch", "--json"], env)
        detail = invoke(runner, ["health", _A, "--no-fetch"], env)

    assert result.exit_code == 0, result.output
    assert router.calls.call_count == 0
    importance = _importance(json.loads(result.stdout), _A)
    assert (importance["level"], importance["fleet_level"], importance["score"]) == (
        "high",
        "low",
        0,
    )
    assert importance["network"]["region"] == "Zachód"
    assert importance["network"]["level"] == "high"
    assert importance["network"]["sole_first_hop_for"] == 1
    assert _importance(json.loads(result.stdout), _B)["network"] is None
    assert "Importance: high (fleet score 0: low; region Zachód: high)" in detail.stdout
    assert "  - region Zachód (mesh network data of " in detail.stdout


def test_without_stored_network_data_importance_is_unchanged(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _seed_network_store(env, fetched_ago=49 * 3600)

    result = invoke(runner, ["health", "--no-fetch", "--json"], env)
    detail = invoke(runner, ["health", _A, "--no-fetch"], env)

    for node in (_A, _B):
        importance = _importance(json.loads(result.stdout), node)
        assert importance["network"] is None
        assert importance["fleet_level"] == importance["level"]
    assert "Importance: low (score 0)" in detail.stdout
    assert "region Zachód" not in detail.stdout


def test_mesh_health_reads_the_network_store_but_never_fetches_it(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    mock_sources: Callable[..., respx.MockRouter],
    rows: dict[str, Any],
) -> None:
    _seed(seed_db)
    _seed_network_store(env)

    router = mock_sources(nodes=_nodes(time.time()))
    _Lorastats(router, rows)
    with router:
        result = invoke(runner, ["health", "--json"], env)
        asked = [str(call.request.url) for call in router.calls]

    assert result.exit_code == 0, result.output
    assert _importance(json.loads(result.stdout), _A)["network"]["region"] == "Zachód"
    assert asked
    raw_path = LORASTATS_PACKETS_RAW_PATH.split("{region}")[1]
    assert not any(raw_path in url for url in asked)
    assert not any("Zach" in url for url in asked)


def test_an_empty_database_says_there_is_nothing_to_assess(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db()

    result = invoke(runner, ["health", "--no-fetch"], env)

    assert result.exit_code == 0
    assert result.stderr.startswith("No active nodes in")
    assert "`mesh adopt` or `mesh provision`" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize("command", ["health", "status"])
def test_a_database_without_active_nodes_asks_nothing(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    command: str,
    archived: bool,
) -> None:
    """It asked loranet, and a source nothing needed being down made it exit 7."""
    gone = NodeRecord(node_id=_A, short_name="Nod5", archived_at=datetime(2026, 1, 1, tzinfo=UTC))
    seed_db(nodes=[gone] if archived else [])

    with respx.mock(assert_all_mocked=True) as router:
        table = invoke(runner, [command], env)
        document = invoke(runner, [command, "--json"], env)
        assert not router.calls

    assert (table.exit_code, document.exit_code) == (0, 0), document.stderr
    parsed = json.loads(document.stdout)
    assert parsed["nodes"] == []
    if command == "health":
        assert (parsed["fetched"], parsed["network_requests"], parsed["refresh"]) == (
            False,
            0,
            None,
        )
        assert "nothing to assess" in document.stderr
    else:
        assert parsed["cache"]["network_requests"] == 0


def test_an_unknown_node_without_a_role_names_the_default_interval(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[NodeRecord(node_id=_A, short_name="Nod5", long_name="Alpha Nod5")])

    result = invoke(runner, ["health", "--no-fetch", _B], env)

    assert result.exit_code == 0, result.output
    assert "(the default node-info interval: its role is unknown)" in result.stdout
    assert "its role's node-info default" not in result.stdout
    assert f"!{_B} is not in the database" in result.stderr

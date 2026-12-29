"""``mesh network`` against respx-mocked lorastats.pl, on the synthetic mini region."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest
import respx

from meshprovision.datasources.loranet import LORANET_NODES_URL, LoranetSource
from meshprovision.datasources.lorastats import LORASTATS_BASE_URL, LORASTATS_NODES_PATH
from meshprovision.datasources.lorastats_region import LORASTATS_PACKETS_RAW_PATH
from meshprovision.datasources.region_memo import REGION_MEMO_FILENAME
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ref_for
from meshprovision.network.store import NETWORK_DIRNAME, RegionStore, region_dirname
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import db_fingerprint, invoke
from tests.unit import network_fixtures as mini

if TYPE_CHECKING:
    from click.testing import CliRunner

pytestmark = pytest.mark.e2e


def _seed(seed_db: Callable[..., Path], keys: dict[str, bytes] | None = None) -> Path:
    owned = {mini.OURS_ONE: mini.KEY_OURS_ONE} if keys is None else keys
    return seed_db(
        nodes=[
            NodeRecord(node_id=mini.OURS_ONE, short_name="Our1", long_name="Our one"),
            NodeRecord(node_id=mini.OURS_TWO, short_name="Our2", long_name="Our two"),
            NodeRecord(node_id=mini.OURS_RELAY, short_name="Our3", long_name="Our three"),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for(node, KeyType.ADMIN_PUBLIC),
                owner_node_id=node,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(key).decode("ascii"),
            )
            for node, key in owned.items()
        ],
    )


def _loranet_dump(now: float) -> dict[str, dict[str, object]]:
    """Loranet's node dump for the mini region: only the router, on external power."""
    return {
        NodeId.from_hex(mini.ROUTER).decimal: {
            "shortName": "Rtr",
            "batteryLevel": 101,
            "voltage": 12.8,
            "uptime": 2 * 86400,
            "chUtil": 7.9,
            "airUtilTx": 1.2,
            "lastDeviceMetrics": int(now) - 600,
        }
    }


class _Lorastats:
    """respx routes for a region's PacketsRaw and Nodes and loranet's dump, recording requests."""

    def __init__(
        self,
        *,
        status: int = 200,
        rows: Sequence[dict[str, object]] = (),
        loranet: Mapping[str, object] | None = None,
        loranet_status: int = 200,
        nodes_status: int = 200,
        region: str = "PL",
    ) -> None:
        now = time.time()
        self.rows = list(rows) or mini.mini_region(now)
        self.nodes = mini.mini_region_nodes(now)
        self.status = status
        self.nodes_status = nodes_status
        self.raw: list[httpx.Request] = []
        self.listed: list[httpx.Request] = []
        self.router = respx.MockRouter(assert_all_called=False)
        base = LORASTATS_BASE_URL
        self.router.get(
            url__startswith=base + LORASTATS_PACKETS_RAW_PATH.format(region=region)
        ).mock(side_effect=self._raw)
        self.router.get(url__startswith=base + LORASTATS_NODES_PATH.format(region=region)).mock(
            side_effect=self._nodes
        )
        self.dump = _loranet_dump(now) if loranet is None else loranet
        self.loranet_status = loranet_status
        self.loranet: list[httpx.Request] = []
        self.router.get(LORANET_NODES_URL).mock(side_effect=self._loranet)

    def _loranet(self, request: httpx.Request) -> httpx.Response:
        self.loranet.append(request)
        if self.loranet_status != 200:
            return httpx.Response(self.loranet_status)
        return httpx.Response(200, json=self.dump)

    def _raw(self, request: httpx.Request) -> httpx.Response:
        self.raw.append(request)
        if self.status != 200:
            return httpx.Response(self.status)
        return httpx.Response(200, json=self.rows)

    def _nodes(self, request: httpx.Request) -> httpx.Response:
        self.listed.append(request)
        if self.nodes_status != 200:
            return httpx.Response(self.nodes_status)
        return httpx.Response(200, json=self.nodes)


def _run(
    runner: CliRunner,
    env: dict[str, str],
    args: Sequence[str],
    lorastats: _Lorastats | None = None,
) -> tuple[Any, _Lorastats]:
    source = lorastats or _Lorastats()
    with source.router:
        result = invoke(runner, ["network", *args], env)
    return result, source


def _age_the_store(env: dict[str, str], seconds: float) -> None:
    """Make the PL store look fetched ``seconds`` earlier."""
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME / region_dirname("PL")
    state_file = path / "state.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    state["fetched_at"] -= seconds
    state_file.write_text(json.dumps(state), encoding="utf-8")


def test_the_key_scan_reports_outsiders_and_exits_zero(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    db = _seed(seed_db)
    before = db_fingerprint(db)

    result, lorastats = _run(runner, env, ["keys", "--region", "PL"])

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "Key scan: PL, last 30 days (data as of " in out
    assert (
        "Coverage: 2 of 2 listed nodes visible (only default-channel NodeInfo carries a key); "
        "10 node(s) advertised a key in the window. No finding is not proof of clean."
    ) in out
    assert "older than a week" not in out
    assert "Our nodes: 1 of 3 advertised a key; no finding involves them." in out
    assert "CRITICAL  clone (outsiders)" in out
    assert "2 nodes heard at the same time: c1000001 Cl1, c2000002 Cl2" in out
    assert "CRITICAL  weak key (outsiders)" in out
    assert "5e000001 Weak: blocklist, low_entropy, small_order" in out
    assert "WARNING   hand-over (outsiders)" in out
    assert "used by 4a000001 Old, then 4a000002 New; the older id was last heard" in out
    assert "INFO      migration (outsiders)" in out
    assert f"11110001 Mig became {mini.MIGRATION_NEW} Mig" in out
    assert "Info: 1 node(s) use a key-derived id (firmware >= 2.8)." in out
    assert (len(lorastats.raw), len(lorastats.listed)) == (1, 1)
    assert dict(lorastats.raw[0].url.params) == {}
    assert db_fingerprint(db) == before


def test_no_key_and_no_raw_packet_is_ever_written_to_the_cache(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    _run(runner, env, ["keys", "--region", "PL"])

    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    text = "".join(p.read_text(encoding="utf-8") for p in cache.rglob("*.json"))
    for key in (mini.KEY_OURS_ONE, mini.KEY_CLONE, mini.KEY_ROUTER):
        assert base64.b64encode(key).decode() not in text
        assert key.hex() not in text
    assert "PacketsRaw" not in text
    keys_file = cache / NETWORK_DIRNAME / region_dirname("PL") / "keys.json"
    assert json.loads(keys_file.read_text(encoding="utf-8"))["region"] == "PL"


def test_a_second_run_within_the_interval_asks_nothing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])

    again, lorastats = _run(runner, env, ["keys", "--region", "PL", "--refresh"])

    assert again.exit_code == 0, again.output
    assert (lorastats.raw, lorastats.listed) == ([], [])
    assert "CRITICAL  clone (outsiders)" in again.stdout


def test_a_later_run_asks_only_since_the_previous_fetch(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])
    _age_the_store(env, 1800)

    _, lorastats = _run(runner, env, ["keys", "--region", "PL"])

    assert len(lorastats.raw) == 1
    assert "since" in lorastats.raw[0].url.params


def test_our_database_key_on_another_id_exits_six(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db, {mini.OURS_ONE: mini.KEY_OURS_ONE, mini.OURS_TWO: mini.KEY_ROUTER})

    result, _ = _run(runner, env, ["keys", "--region", "PL"])

    assert result.exit_code == 6, result.output
    assert "CRITICAL  our key on another id (ours)" in result.stdout
    assert (
        f"{mini.OURS_TWO} Our2's database key is advertised by {mini.ROUTER} Rtr" in result.stdout
    )


def test_our_id_with_another_key_is_a_warning(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db, {mini.OURS_ONE: hashlib.sha256(b"an older key").digest()})

    result, _ = _run(runner, env, ["keys", "--region", "PL"])

    assert result.exit_code == 0, result.output
    assert "WARNING   our id, other key (ours)" in result.stdout
    assert "Our nodes: 1 of 3 advertised a key; 1 finding(s) involve them." in result.stdout


def test_json_names_every_finding_by_its_key_digest(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, ["keys", "--region", "PL", "--json"])

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert sorted(document) == [
        "cross_region",
        "days",
        "differs",
        "exit_code",
        "fleet_nodes",
        "generated_at",
        "not_recorded",
        "recorded",
        "refresh",
        "regions",
    ]
    assert document["cross_region"] == []
    assert (document["days"], document["fleet_nodes"], document["exit_code"]) == (30, 3, 0)
    assert document["refresh"] == {
        "refreshed": ["PL"],
        "failures": [],
        "skipped_rows": 0,
        "busy": [],
    }
    (region,) = document["regions"]
    assert sorted(region) == [
        "coverage",
        "data_as_of",
        "derived_ids",
        "findings",
        "fleet_seen",
        "nodes_listed",
        "nodes_with_key",
        "region",
        "stale",
    ]
    assert (region["region"], region["nodes_with_key"], region["nodes_listed"]) == ("PL", 10, 2)
    assert region["coverage"] == {
        "listed": 2,
        "listed_visible": 2,
        "with_key": 10,
        "note": "Only default-channel NodeInfo is visible; no finding is not proof of clean.",
    }
    assert region["stale"] is False
    assert region["fleet_seen"] == [mini.OURS_ONE]
    assert region["derived_ids"] == [mini.MIGRATION_NEW]
    clone = region["findings"][0]
    assert clone == {
        "kind": "clone",
        "severity": "critical",
        "key": clone["key"],
        "nodes": list(mini.CLONES),
        "fleet": False,
        "checks": [],
        "last_heard": None,
    }
    assert clone["key"].startswith("sha256:") and len(clone["key"]) == 23
    assert [f["kind"] for f in region["findings"]] == ["clone", "weak-key", "handover", "migration"]


def _neighbour_region(now: float) -> list[dict[str, object]]:
    """A second region's rows: a third id on the mini region's clone and hand-over keys."""
    adverts = (
        ("c3000003", mini.KEY_CLONE, now - 2000, "Cl3"),
        ("4a000003", mini.KEY_HANDOVER, now - 600, "Nxt"),
    )
    return [
        mini.row(
            mini.packet(int(node, 16), number, port=port, payload=payload),
            time=when,
        )
        for number, (node, key, when, short) in enumerate(adverts, start=1)
        for port, payload in (mini.node_info(int(node, 16), key, short_name=short),)
    ]


def test_two_regions_judge_a_key_across_both(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])
    neighbour = _Lorastats(region="DE", rows=_neighbour_region(time.time()))
    _run(runner, env, ["keys", "--region", "DE"], neighbour)
    both = ["keys", "--region", "PL", "--region", "DE", "--no-fetch"]

    text, _ = _run(runner, env, both)
    as_json, _ = _run(runner, env, [*both, "--json"])

    assert text.exit_code == 0, text.output
    assert "Across regions: PL, DE" in text.stdout
    assert "3 nodes heard at the same time: c1000001 Cl1, c2000002 Cl2, c3000003 Cl3" in (
        text.stdout
    )
    assert "    c3000003 Cl3: DE" in text.stdout
    document = json.loads(as_json.stdout)
    by_kind = {item["kind"]: item for item in document["cross_region"]}
    assert sorted(by_kind) == ["clone", "handover"]
    clone, handover = by_kind["clone"], by_kind["handover"]
    assert clone["regions"] == {"c1000001": ["PL"], "c2000002": ["PL"], "c3000003": ["DE"]}
    assert (clone["severity"], clone["fleet"], clone["checks"]) == ("critical", False, [])
    assert clone["last_heard"] is None
    assert handover["nodes"] == ["4a000001", "4a000002", "4a000003"]
    assert handover["last_heard"] is not None
    assert handover["last_heard"].endswith("Z")
    assert document["exit_code"] == 0


def test_the_keys_help_names_the_across_regions_section(
    runner: CliRunner, env: dict[str, str]
) -> None:
    keys_help = invoke(runner, ["network", "keys", "--help"], env)
    relays_help = invoke(runner, ["network", "relays", "--help"], env)

    assert keys_help.exit_code == 0, keys_help.output
    flat = " ".join(keys_help.stdout.split())
    assert "an Across regions section pools them" in flat
    assert "With two or more that have data, an Across regions section judges" in flat
    assert "Across regions" not in relays_help.stdout


def test_a_rate_limit_without_stored_data_exits_three(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, lorastats = _run(runner, env, ["keys", "--region", "PL"], _Lorastats(status=429))

    assert result.exit_code == 3, result.output
    assert "no data yet" in result.stdout
    assert lorastats.listed == []
    # Round 75 F2: STDERR says so for every exit 3, not only with --no-fetch.
    assert "No data for PL: the fetch failed and nothing is stored yet." in result.stderr


def test_a_region_another_process_is_fetching_says_so_instead_of_no_data(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """r78 check: it said "showing the stored data" and "lorastats returned none"."""
    _seed(seed_db)
    store = RegionStore(Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME)

    with store.fetch_lock("PL") as busy:
        assert busy is False
        result, lorastats = _run(runner, env, ["keys", "--region", "PL"])

    assert result.exit_code == 3, result.output
    assert lorastats.raw == []
    assert "another mesh process is fetching its raw packets" in result.stdout
    assert "No data for PL yet: another mesh process is fetching it" in result.stderr
    assert "stored data" not in result.output
    assert "lorastats returned none" not in result.stderr


@pytest.mark.parametrize("view", [["keys"], ["relays"], ["impact", mini.ROUTER], ["graph"]])
def test_every_view_lists_a_region_another_process_is_fetching_in_its_json(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], view: list[str]
) -> None:
    """r79: refresh had no "busy", so a skipped region looked merely not due."""
    _seed(seed_db)
    store = RegionStore(Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME)

    with store.fetch_lock("PL") as busy:
        assert busy is False
        result, _ = _run(runner, env, [*view, "--region", "PL", "--json"])

    assert result.exit_code == 3, result.output
    refresh = json.loads(result.stdout)["refresh"]
    assert refresh == {"refreshed": [], "failures": [], "skipped_rows": 0, "busy": ["PL"]}


def test_a_region_both_busy_and_failed_names_both_on_exit(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    store = RegionStore(Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME)

    with store.fetch_lock("PL") as busy:
        assert busy is False
        result, _ = _run(runner, env, ["keys", "--region", "PL"], _Lorastats(nodes_status=500))

    assert result.exit_code == 3, result.output
    stderr = " ".join(result.stderr.split())
    assert "another mesh process is fetching it" in stderr
    assert "the rest of the fetch failed" in stderr


def test_a_failed_fetch_with_json_still_says_why_on_stderr(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, ["keys", "--region", "PL", "--json"], _Lorastats(status=503))

    assert result.exit_code == 3, result.output
    assert json.loads(result.stdout)
    assert "No data for PL: the fetch failed and nothing is stored yet." in result.stderr


def test_a_failed_refresh_with_stored_data_exits_seven_and_shows_it(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])
    _age_the_store(env, 3600)

    result, _ = _run(runner, env, ["keys", "--region", "PL"], _Lorastats(status=503))

    assert result.exit_code == 7, result.output
    assert "CRITICAL  clone (outsiders)" in result.stdout
    assert "PL: " in result.stdout


def test_no_fetch_asks_nothing_and_needs_no_contact(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])
    offline = {key: value for key, value in env.items() if key != "MESHPROVISION_CONTACT"}

    result, lorastats = _run(runner, offline, ["keys", "--region", "PL", "--no-fetch"])

    assert result.exit_code == 0, result.output
    assert (lorastats.raw, lorastats.listed) == ([], [])
    assert "Nothing fetched (--no-fetch): stored data only." in result.stdout
    assert "CRITICAL  clone (outsiders)" in result.stdout


def test_no_fetch_without_stored_data_says_nothing_about_findings(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """r84 D6: "No key finding." under "(no data yet)" read as a clean scan."""
    _seed(seed_db)

    result, lorastats = _run(runner, env, ["keys", "--region", "PL", "--no-fetch"])

    assert result.exit_code == 3, result.output
    assert (lorastats.raw, lorastats.listed) == ([], [])
    assert "no data yet" in result.stdout
    assert "No stored data for PL" in result.stderr
    for line in ("No key finding.", "Our nodes:", "Coverage:"):
        assert line not in result.stdout


def test_no_fetch_on_a_store_older_than_a_week_says_the_data_is_stale(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])
    _age_the_store(env, 9 * 86400)

    result, lorastats = _run(runner, env, ["keys", "--region", "PL", "--no-fetch"])
    as_json, _ = _run(runner, env, ["keys", "--region", "PL", "--no-fetch", "--json"])

    assert result.exit_code == 0, result.output
    assert lorastats.raw == [] and lorastats.listed == []
    assert "PL data is 9 days old (older than a week); findings may be out of date" in (
        result.stdout
    )
    assert "lorastats' node list not available" in result.stdout
    assert json.loads(as_json.stdout)["regions"][0]["stale"] is True


def test_no_fetch_ignores_a_placeholder_contact_it_never_sends(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])
    placeholder = {**env, "MESHPROVISION_CONTACT": "you@example.com"}

    result, lorastats = _run(runner, placeholder, ["keys", "--region", "PL", "--no-fetch"])

    assert result.exit_code == 0, result.output
    assert (lorastats.raw, lorastats.listed) == ([], [])
    assert "MESHPROVISION_CONTACT" not in result.stderr


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX ownership")
def test_no_fetch_refuses_a_cache_dir_others_can_write(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.chmod(0o777)

    result, _ = _run(runner, env, ["keys", "--region", "PL", "--no-fetch"])

    assert result.exit_code == 2, result.output
    assert f"Refusing to use the cache directory {cache}" in result.stderr


def test_no_fetch_without_stored_data_exits_three(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, ["keys", "--region", "PL", "--no-fetch"])

    assert result.exit_code == 3, result.output
    assert "No stored data for PL; run without --no-fetch to fetch it." in result.stderr


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--region", "../Nodes"], id="malformed-region"),
        pytest.param(["--region", "PL", "--refresh", "--no-fetch"], id="refresh-and-no-fetch"),
        pytest.param([], id="no-region-known"),
    ],
)
def test_bad_options_exit_two_without_a_request(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], args: list[str]
) -> None:
    _seed(seed_db)

    result, lorastats = _run(runner, env, ["keys", *args])

    assert result.exit_code == 2, result.output
    assert (lorastats.raw, lorastats.listed) == ([], [])


def test_without_region_our_nodes_remembered_regions_are_used(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    memo = Path(env["MESHPROVISION_CACHE_DIR"]) / REGION_MEMO_FILENAME
    memo.parent.mkdir(parents=True, exist_ok=True)
    entry = {"region": "PL", "stored_at": time.time()}
    memo.write_text(
        json.dumps({"version": 1, "nodes": {mini.OURS_ONE: entry, mini.OURS_TWO: entry}}),
        encoding="utf-8",
    )

    result, lorastats = _run(runner, env, ["keys"])

    assert result.exit_code == 0, result.output
    assert "Key scan: PL," in result.stdout
    assert len(lorastats.raw) == 1


def test_names_from_the_air_are_made_terminal_safe(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    now = time.time()
    port, payload = mini.node_info(0xC3000003, mini.KEY_CLONE, short_name="\x1b[2J")
    hostile = mini.row(mini.packet(0xC3000003, 999, port=port, payload=payload), time=now - 2000)

    result, _ = _run(
        runner, env, ["keys", "--region", "PL"], _Lorastats(rows=[*mini.mini_region(now), hostile])
    )

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.stdout
    assert "c3000003 \\x1b[2J" in result.stdout


def _cells(out: str, first: str) -> list[str]:
    """Split the table row starting with ``first`` into its cells."""
    (line,) = [line for line in out.splitlines() if line.strip().startswith(first)]
    return [cell for cell in line.strip().split("  ") if cell.strip()]


def test_relays_shows_the_relays_we_depend_on(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    db = _seed(seed_db)
    before = db_fingerprint(db)

    result, lorastats = _run(runner, env, ["relays", "--region", "PL"])

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "Relays we depend on but don't own: PL, last 24 h (data as of " in out
    assert "20 of our packets, 10 of their receptions relayed; 153 relayed receptions" in out
    router = [cell.strip() for cell in _cells(out, mini.ROUTER)]
    assert router[:4] == [mini.ROUTER, "Rtr", "ROUTER", "high"]
    assert router[4:9] == ["70.0%", "1", f"{mini.OURS_ONE} Our1", "69.9%", "2 (max 100.0%)"]
    assert router[-1] == "id not key-derived"
    ambiguous = [cell.strip() for cell in _cells(out, "0xe4")]
    assert ambiguous[:3] == ["0xe4", "ambiguous (e10000e4, e20000e4, e30000e4)", "-"]
    assert mini.COLLIDER not in out
    assert "Shares are of receptions at gateways, by last hop." in out
    assert (len(lorastats.raw), len(lorastats.listed)) == (1, 1)
    assert db_fingerprint(db) == before


def test_relays_show_each_relays_device_health_from_one_loranet_download(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, lorastats = _run(runner, env, ["relays", "--region", "PL", "--all"])

    assert result.exit_code == 0, result.output
    router = [cell.strip() for cell in _cells(result.stdout, mini.ROUTER)]
    assert router[-2] == "ext 12.80V, up 2d, ChU 7.9%"
    assert router[-1] == "id not key-derived"
    assert "Device" in result.stdout
    assert "not in loranet" in result.stdout
    assert len(lorastats.loranet) == 1
    assert "loranet" not in result.stderr


def test_a_freshly_rebooted_relay_on_a_low_battery_is_noted(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    now = time.time()
    dump = {
        NodeId.from_hex(mini.ROUTER).decimal: {
            "batteryLevel": 15,
            "uptime": 65,
            "lastDeviceMetrics": int(now) - 60,
        }
    }

    result, _ = _run(runner, env, ["relays", "--region", "PL"], _Lorastats(loranet=dump))

    router = [cell.strip() for cell in _cells(result.stdout, mini.ROUTER)]
    assert router[-2] == "15%, up 1m"
    assert router[-1] == "id not key-derived; rebooted <1h ago; battery low"


def test_absurd_device_numbers_from_loranet_are_left_out(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    dump = {
        NodeId.from_hex(mini.ROUTER).decimal: {
            "batteryLevel": -5,  # above 100 would be external power
            "voltage": 1e308,
            "chUtil": 1e308,
            "uptime": -100,
            "lastDeviceMetrics": int(time.time()) - 60,
        }
    }

    result, _ = _run(runner, env, ["relays", "--region", "PL"], _Lorastats(loranet=dump))

    router = [cell.strip() for cell in _cells(result.stdout, mini.ROUTER)]
    assert router[-2:] == ["-", "id not key-derived"]


def test_relays_without_fetching_ask_loranet_nothing_and_say_so(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["relays", "--region", "PL"])

    result, lorastats = _run(runner, env, ["relays", "--region", "PL", "--no-fetch"])

    assert result.exit_code == 0, result.output
    assert lorastats.loranet == []
    assert "loranet not asked (--no-fetch): no device health." in result.stdout
    router = [cell.strip() for cell in _cells(result.stdout, mini.ROUTER)]
    assert router[-2] == "-"
    assert "not in loranet" not in result.stdout


def test_a_loranet_failure_exits_seven_and_keeps_the_table(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, lorastats = _run(
        runner, env, ["relays", "--region", "PL"], _Lorastats(loranet_status=500)
    )

    assert result.exit_code == 7, result.output
    assert len(lorastats.loranet) >= 1
    assert "loranet: " in result.stdout
    router = [cell.strip() for cell in _cells(result.stdout, mini.ROUTER)]
    assert router[-2:] == ["-", "id not key-derived"]


@pytest.mark.parametrize("view", [["keys"], ["impact"]])
def test_keys_and_impact_never_ask_loranet(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], view: list[str]
) -> None:
    _seed(seed_db)

    result, lorastats = _run(runner, env, [*view, "--region", "PL"])

    assert result.exit_code == 0, result.output
    assert lorastats.loranet == []


def test_relays_all_lists_every_relay_but_ours_by_region_share(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, ["relays", "--region", "PL", "--all"])

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "Relays by share of relayed traffic: PL" in out
    order = [line.split()[0] for line in out.splitlines() if line.startswith("  ") and line.split()]
    assert order[1:] == [mini.ROUTER, "0xe4", mini.COLLIDER]
    assert mini.OURS_RELAY not in out
    collider = [cell.strip() for cell in _cells(out, mini.COLLIDER)]
    assert collider[3] == "high"


def test_relays_limit_and_a_mute_node_are_respected(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, ["relays", "--region", "PL", "--all", "--limit", "1"])

    assert result.exit_code == 0, result.output
    assert "2 more (--limit)." in result.stdout
    assert mini.ROUTER in result.stdout
    assert "0xe4" not in result.stdout and mini.COLLIDER not in result.stdout
    assert mini.MUTE not in result.stdout


def test_relays_json_carries_every_row_and_field(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, ["relays", "--region", "PL", "--json", "--limit", "1"])

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert sorted(document) == [
        "days",
        "differs",
        "exit_code",
        "generated_at",
        "loranet",
        "not_recorded",
        "recorded",
        "refresh",
        "regions",
    ]
    assert document["loranet"]["asked"] is True
    assert document["loranet"]["error"] is None
    (region,) = document["regions"]
    assert (
        region["relayed_receptions"],
        region["our_packets"],
        region["our_relayed_receptions"],
    ) == (153, 20, 10)
    router, ambiguous = region["relays"]
    assert router == {
        "byte": 0x61,
        "node": mini.ROUTER,
        "confidence": "high",
        "learned_at": None,
        "candidates": [
            {
                "node": mini.ROUTER,
                "coverage": 1.0,
                "distance_db": router["candidates"][0]["distance_db"],
            }
        ],
        "relayed_receptions": 107,
        "region_share": 0.6993,
        "origins": 3,
        "our_receptions": 7,
        "our_share": 0.7,
        "our_origins": [mini.OURS_ONE],
        "our_sole_first_hop": [mini.OURS_ONE],
        "our_sole_path_packets": 7,
        "gateways_relying": 2,
        "max_gateway_share": 1.0,
        "gateways_hearing_directly": 2,
        "role": "ROUTER",
        "last_seen": router["last_seen"],
        "last_boot": None,
        "gaps": ["id not key-derived"],
        "device": {
            "source": "loranet",
            "battery_level": None,
            "external_power": True,
            "voltage": 12.8,
            "uptime_seconds": 2 * 86400,
            "channel_utilization": 7.9,
            "air_util_tx": 1.2,
            "metrics_at": router["device"]["metrics_at"],
        },
    }
    assert router["device"]["metrics_at"].endswith("Z")
    assert router["candidates"][0]["distance_db"] < 4
    assert router["last_seen"].endswith("Z")
    assert (ambiguous["byte"], ambiguous["node"], ambiguous["confidence"]) == (
        0xE4,
        None,
        "ambiguous",
    )
    assert [c["node"] for c in ambiguous["candidates"]] == list(mini.AMBIGUOUS)


_MARKUP_NAMES = ("[/]", "[link=https://x]a[/link]")


def _hostile_rows(now: float, name: str) -> list[dict[str, object]]:
    """The mini region, with the router and a third clone named ``name`` (rich markup)."""
    rows = mini.mini_region(now)
    for number, key in ((0xC3000003, mini.KEY_CLONE), (int(mini.ROUTER, 16), mini.KEY_ROUTER)):
        port, payload = mini.node_info(number, key, short_name=name, role=2)
        built = mini.packet(number, 4242, port=port, payload=payload)
        rows.append(mini.row(built, gateway=mini.G1, time=now - 1000))
    return rows


@pytest.mark.parametrize("name", _MARKUP_NAMES)
@pytest.mark.parametrize("view", [["keys"], ["relays"], ["impact", mini.ROUTER], ["graph"]])
def test_a_name_that_is_rich_markup_is_printed_as_text(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    view: list[str],
    name: str,
) -> None:
    _seed(seed_db)
    source = _Lorastats(rows=_hostile_rows(time.time(), name))

    result, _ = _run(runner, env, [*view, "--region", "PL"], source)

    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.stdout
    assert name in result.stdout


def test_a_learned_relay_is_stamped_with_its_datas_time_not_renewed_offline(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["relays", "--region", "PL"])
    directory = Path(env["MESHPROVISION_CACHE_DIR"]) / NETWORK_DIRNAME / region_dirname("PL")
    fetched_at = json.loads((directory / "state.json").read_text(encoding="utf-8"))["fetched_at"]
    learned = json.loads((directory / "relays.json").read_text(encoding="utf-8"))["relays"]
    assert {byte: entry[1] for byte, entry in learned.items()} == {
        str(0x61): fetched_at,
        str(0x03): fetched_at,
        str(0xBC): fetched_at,
    }
    _age_the_store(env, 3600)
    before = (directory / "relays.json").read_bytes()

    result, _ = _run(runner, env, ["relays", "--region", "PL", "--no-fetch"])

    assert result.exit_code == 0, result.output
    assert (directory / "relays.json").read_bytes() == before


def test_impact_sums_up_what_depends_on_our_nodes(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    db = _seed(seed_db)
    before = db_fingerprint(db)

    result, _ = _run(runner, env, ["impact", "--region", "PL"])

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "Impact of our nodes: PL, last 24 h (data as of " in out
    assert "Our nodes carried 25 of 153 relayed receptions (16.3%); possibly 0 more" in out
    assert "1 of 3 origins (with >= 20 relayed receptions) got >= 50% via us, 1 >= 80%;" in out
    assert "1 of 3 gateways >= 50%, 0 >= 80%; 25 of 122 outsider packets" in out
    assert [cell.strip() for cell in _cells(out, mini.OURS_RELAY)] == [
        mini.OURS_RELAY,
        "Our3",
        "0x03: high",
        "16.3%",
        "1",
        "1",
        "1",
        "0",
        "high",
    ]
    assert _cells(out, mini.OURS_TWO)[2].strip() == f"0xbc: attributed to {mini.COLLIDER}"
    assert _cells(out, mini.OURS_ONE)[2].strip() == "0x01: not seen as a relay"
    assert "not what breaks without it" in out
    assert db_fingerprint(db) == before


def test_impact_of_any_node_in_detail(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, ["impact", "--region", "PL", mini.ROUTER, f"!{mini.OURS_TWO}"])

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert f"Impact of {mini.ROUTER} Rtr: PL" in out
    assert "Carried 107 of 153 relayed receptions (69.9%)." in out
    assert "via it: a1000011 (100.0%), a2000012 (100.0%)" in out
    assert "via it: 6a000072 (100.0%), 6a000071 (85.1%)" in out
    assert "Was the only first hop seen of: a1000011, a2000012" in out
    assert "Packets whose every reception it relayed last: 57" in out
    assert f"Impact of {mini.OURS_TWO} Our2: PL" in out
    assert f"Relay byte 0xbc: attributed to {mini.COLLIDER}" in out
    assert out.count("Level: high") == 1 and out.count("Level: low") == 1


def test_impact_json(runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]) -> None:
    _seed(seed_db)

    summary, _ = _run(runner, env, ["impact", "--region", "PL", "--json"])
    detail, _ = _run(runner, env, ["impact", "--region", "PL", "--json", mini.OURS_RELAY])

    assert summary.exit_code == detail.exit_code == 0
    (region,) = json.loads(summary.stdout)["regions"]
    assert region["fleet"] == {
        "relayed_receptions": 153,
        "carried": 25,
        "possibly_carried": 0,
        "origins_judged": 3,
        "origins_relying_half": 1,
        "origins_relying_most": 1,
        "gateways_judged": 3,
        "gateways_relying_half": 1,
        "gateways_relying_most": 0,
        "outsider_packets": 122,
        "sole_path_packets": 25,
        "only_gateway_origins": 0,
    }
    assert [node["node"] for node in region["nodes"]] == [
        mini.OURS_ONE,
        mini.OURS_RELAY,
        mini.OURS_TWO,
    ]
    (node,) = json.loads(detail.stdout)["regions"][0]["nodes"]
    assert node == {
        "node": mini.OURS_RELAY,
        "relay_byte": 3,
        "relay_confidence": "high",
        "relay_attributed_to": mini.OURS_RELAY,
        "carried": 25,
        "carried_share": 0.1634,
        "origins_relying": [{"node": "a3000013", "share": 1.0}],
        "gateways_relying": [{"node": mini.G3, "share": 0.6944}],
        "sole_first_hop_for": ["a3000013"],
        "sole_path_packets": 25,
        "only_gateway_for": [],
        "level": "high",
    }
    assert "fleet" not in json.loads(detail.stdout)["regions"][0]


def test_impact_refuses_a_malformed_node(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, lorastats = _run(runner, env, ["impact", "--region", "PL", "not-a-node"])

    assert result.exit_code == 2, result.output
    assert lorastats.raw == []


@pytest.mark.parametrize("view", [["impact"], ["graph"]])
def test_our_own_name_in_a_table_is_printed_as_text(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], view: list[str]
) -> None:
    seed_db(nodes=[NodeRecord(node_id=mini.OURS_RELAY, short_name="[/]", long_name="Our three")])

    result, _ = _run(runner, env, [*view, "--region", "PL"])

    assert result.exit_code == 0, result.output
    assert f"{mini.OURS_RELAY}   [/]" in result.stdout


def test_graph_keeps_observed_and_inferred_apart(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    db = _seed(seed_db)
    before = db_fingerprint(db)

    result, _ = _run(runner, env, ["graph", "--region", "PL"])

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "Relay graph: PL, last 24 h (data as of " in out
    assert "15 nodes, 16 edges (MQTT joins every gateway); 11 relayed receptions left out" in out
    assert out.count("Not claimed: ") == 5
    assert "Not claimed: loranet neighbour lists are what a node reported hearing" in out
    assert "loranet neighbour lists: 0 report(s) in the window" in out
    observed = out.index("Observed: sole first hops")
    inferred = out.index("Inferred: cut vertices toward MQTT")
    assert observed < inferred
    assert (
        f"{mini.ROUTER} Rtr was the only first hop of a1000011, a2000012, {mini.OURS_ONE} Our1"
        in out
    )
    assert f"{mini.ROUTER} Rtr cuts off a1000011, a2000012" in out
    assert f"{mini.G3} cuts off a3000013" in out
    assert "a4000014" not in out[inferred:]
    row = [cell.strip() for cell in _cells(out, mini.OURS_ONE)]
    assert row == [
        mini.OURS_ONE,
        "Our1",
        "1",
        "1",
        f"{mini.ROUTER} Rtr",
        "0",
        "single point (1 path); single observed first hop",
    ]
    assert db_fingerprint(db) == before


def test_graph_json_lists_every_edge_with_its_evidence(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)

    result, _ = _run(runner, env, ["graph", "--region", "PL", "--json"])

    assert result.exit_code == 0, result.output
    document = json.loads(result.stdout)
    assert sorted(document) == [
        "days",
        "differs",
        "exit_code",
        "generated_at",
        "loranet",
        "not_claimed",
        "not_recorded",
        "recorded",
        "refresh",
        "regions",
    ]
    assert len(document["not_claimed"]) == 5
    (region,) = document["regions"]
    assert sorted(region) == [
        "data_as_of",
        "edges",
        "inferred_cut_vertices",
        "left_out_receptions",
        "nodes",
        "observed_sole_first_hops",
        "ours",
        "region",
        "with_loranet",
    ]
    assert (region["nodes"], region["left_out_receptions"], len(region["edges"])) == (15, 11, 16)
    edges = {(e["a"], e["b"]): e["evidence"] for e in region["edges"]}
    assert edges[(mini.G1, mini.ROUTER)] == {"direct": 6, "relayed": 57}
    assert edges[(mini.G1, "MQTT")] == {"gateway": 1}
    assert edges[("a1000011", mini.ROUTER)] == {"first_hop": 50}
    assert {
        "origin": "a3000013",
        "first_hop": mini.OURS_RELAY,
        "events": 25,
        "share": 1.0,
    } in region["observed_sole_first_hops"]
    assert {"node": mini.OURS_RELAY, "cuts_off": ["a3000013"]} in region["inferred_cut_vertices"]
    assert region["ours"][0] == {
        "node": mini.OURS_ONE,
        "paths_to_mqtt": 1,
        "first_hops": 1,
        "sole_first_hop": mini.ROUTER,
        "gateways": 0,
        "note": "single point (1 path); single observed first hop",
    }


def _neighbors_dump(now: float) -> dict[str, dict[str, object]]:
    """The mini dump, plus an origin the router cuts off reporting a gateway it heard."""
    dump = _loranet_dump(now)
    dump[NodeId.from_hex("a1000011").decimal] = {
        "neighbors": {
            NodeId.from_hex(mini.G1).decimal: {"snr": 5.5, "updated": int(now) - 600},
            NodeId.from_hex(mini.G2).decimal: {"updated": int(now) - 40 * 86400},
            NodeId.from_hex("77777777").decimal: {"updated": int(now) - 600},
        }
    }
    return dump


def test_graph_reports_loranet_neighbour_lists_apart(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    lorastats = _Lorastats(loranet=_neighbors_dump(time.time()))

    result, _ = _run(runner, env, ["graph", "--region", "PL"], lorastats)
    document, _ = _run(
        runner, env, ["graph", "--region", "PL", "--json"], _Lorastats(loranet=lorastats.dump)
    )
    plain, _ = _run(runner, env, ["graph", "--region", "PL", "--json", "--no-fetch"])

    assert result.exit_code == 0, result.output
    out = result.stdout
    assert "loranet neighbour lists: 1 report(s) in the window between nodes of the graph" in out
    assert (
        f"{mini.ROUTER} Rtr cuts off a1000011, a2000012; loranet neighbour lists show another "
        "path for 1 of 2" in out
    )
    (region,) = json.loads(document.stdout)["regions"]
    (before,) = json.loads(plain.stdout)["regions"]
    for observed in ("nodes", "observed_sole_first_hops", "inferred_cut_vertices", "ours"):
        assert region[observed] == before[observed]
    edges = {(e["a"], e["b"]): e["evidence"] for e in region["edges"]}
    assert edges[(mini.G1, "a1000011")] == {"loranet_neighbor": 1}
    assert "77777777" not in json.dumps(region)
    with_loranet = region["with_loranet"]
    assert with_loranet["reports"] == 1
    assert with_loranet["edges_only_from_loranet"] == 1
    assert {"node": mini.ROUTER, "cuts_off": ["a2000012"]} in with_loranet["cut_vertices"]


def test_graph_without_fetching_has_no_loranet_edges(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["graph", "--region", "PL"])

    result, lorastats = _run(runner, env, ["graph", "--region", "PL", "--no-fetch", "--json"])

    assert result.exit_code == 0, result.output
    assert lorastats.loranet == []
    document = json.loads(result.stdout)
    assert document["loranet"] == {"asked": False, "data_as_of": None, "error": None}
    assert len(document["not_claimed"]) == 4
    (region,) = document["regions"]
    assert region["with_loranet"] is None
    assert all("loranet_neighbor" not in e["evidence"] for e in region["edges"])


@pytest.mark.parametrize("view", ["relays", "graph"])
def test_a_neighbour_time_too_large_for_a_float_breaks_nothing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], view: str
) -> None:
    _seed(seed_db)
    dump = _neighbors_dump(time.time())
    dump[NodeId.from_hex("a2000012").decimal] = {
        "neighbors": {NodeId.from_hex(mini.G1).decimal: {"updated": 10**400}}
    }

    result, _ = _run(runner, env, [view, "--region", "PL"], _Lorastats(loranet=dump))

    assert result.exit_code == 0, result.output
    assert mini.ROUTER in result.stdout


def test_relays_never_read_the_neighbour_lists(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(seed_db)

    def boom(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("relays read the neighbour lists")

    monkeypatch.setattr(LoranetSource, "reported_neighbors", boom)

    result, _ = _run(runner, env, ["relays", "--region", "PL"])

    assert result.exit_code == 0, result.output


def test_graph_without_fetching_says_the_neighbour_lists_were_not_read(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db)
    _run(runner, env, ["graph", "--region", "PL"])

    result, _ = _run(runner, env, ["graph", "--region", "PL", "--no-fetch"])

    assert "loranet not asked (--no-fetch): no neighbour lists." in result.stdout
    assert "device health" not in result.stdout


def test_a_remembered_region_that_is_not_valid_text_is_skipped(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """r84 C2: it ended ``mesh network keys`` in a UnicodeEncodeError traceback."""
    _seed(seed_db)
    _run(runner, env, ["keys", "--region", "PL"])
    memo = Path(env["MESHPROVISION_CACHE_DIR"]) / REGION_MEMO_FILENAME
    now = time.time()
    nodes = {
        mini.OURS_ONE: {"region": "PL", "stored_at": now},
        mini.OURS_TWO: {"region": "\ud800", "stored_at": now},
    }
    memo.write_text(json.dumps({"version": 1, "nodes": nodes}), encoding="utf-8")

    result, lorastats = _run(runner, env, ["keys", "--no-fetch"])

    assert result.exit_code == 0, result.output
    assert (lorastats.raw, lorastats.listed) == ([], [])
    assert "Key scan: PL," in result.stdout


def test_a_region_argument_that_is_not_valid_text_is_refused(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """r84 C2: a non-UTF-8 argument arrives as a lone surrogate (surrogateescape)."""
    _seed(seed_db)

    result, lorastats = _run(runner, env, ["keys", "--region", "PL\udcff", "--no-fetch"])

    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert result.exit_code not in (0, 1), result.output
    assert "Invalid lorastats region" in result.stderr
    assert (lorastats.raw, lorastats.listed) == ([], [])

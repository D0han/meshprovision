"""``watch`` end to end: exit codes, output, warnings, and clearing the cell."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from meshprovision.datasources.lorastats import LORASTATS_BASE_URL
from meshprovision.datasources.lorastats_region import LORASTATS_PACKETS_RAW_PATH
from meshprovision.db.nodes import NodeRecord
from meshprovision.health.history import HOUR_SECONDS, HourBucket, NodeHistory
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.nodeid import NodeId
from tests.conftest import WIDE_TERMINAL_COLUMNS
from tests.e2e.conftest import db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    import respx
    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_HOUR = 3600
_AGES = {"online": 60, "stale": 10 * _HOUR, "offline": 48 * _HOUR}
_NODE = "deadbe01"
_STATUS = ["status", "--no-history-refresh"]


@pytest.fixture
def fleets_file(env: dict[str, str]) -> Path:
    path = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    path.write_text(
        "fleets: {hilltops: {watch: critical}, friends: {manage: false, watch: quiet}, town: }\n",
        encoding="utf-8",
    )
    return path


@pytest.fixture
def mesh(
    runner: CliRunner, env: dict[str, str], mock_sources: Callable[..., respx.MockRouter]
) -> Callable[..., Result]:
    """Run a command with the nodes given last heard as long ago as their state says."""

    def _run(argv: list[str], **states: str) -> Result:
        now = int(time.time())
        heard = {
            node: {"seenBy": {"gw1": now - _AGES[state]}}
            for node, state in states.items()
            if state != "unseen"
        }
        with mock_sources(nodes=heard) as router:
            router.get(
                url__startswith=LORASTATS_BASE_URL + LORASTATS_PACKETS_RAW_PATH.format(region="PL")
            ).mock(return_value=httpx.Response(200, json=[]))
            return invoke(runner, argv, {**env, "COLUMNS": WIDE_TERMINAL_COLUMNS})

    return _run


def _row(node_id: str = _NODE, **cells: Any) -> NodeRecord:
    return NodeRecord(
        node_id=node_id, short_name=f"EX{node_id[-1]}", long_name=f"Example {node_id}", **cells
    )


# --- exit codes ---------------------------------------------------------------------------


@pytest.mark.parametrize("by_fleet", [False, True], ids=["cell", "fleet"])
@pytest.mark.parametrize(
    ("watch", "state", "status_code", "health_code"),
    [
        ("critical", "online", 0, 0),
        ("critical", "stale", 7, 7),
        ("critical", "offline", 7, 7),
        ("critical", "unseen", 7, 7),
        ("normal", "online", 0, 0),
        ("normal", "stale", 0, 0),
        ("normal", "offline", 7, 7),
        ("normal", "unseen", 7, 7),
        ("quiet", "stale", 0, 0),
        ("quiet", "offline", 0, 0),
        ("quiet", "unseen", 0, 0),
    ],
)
def test_the_exit_codes(
    mesh: Callable[..., Result],
    seed_db: Callable[..., Path],
    fleets_file: Path,
    watch: str,
    state: str,
    status_code: int,
    health_code: int,
    by_fleet: bool,
) -> None:
    fleet = {"critical": "hilltops", "normal": "town", "quiet": "friends"}[watch]
    path = seed_db(nodes=[_row(fleet=fleet) if by_fleet else _row(watch=watch)])
    before = db_fingerprint(path)

    status = mesh(_STATUS, **{_NODE: state})
    health = mesh(["health"], **{_NODE: state})

    assert status.exit_code == status_code, status.stderr
    assert health.exit_code == health_code, health.stderr
    assert "EX1" in status.stdout
    assert "EX1" in health.stdout
    assert db_fingerprint(path) == before


def test_the_full_detail_counts_the_level_too(
    mesh: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    for watch, code in (("critical", 7), ("normal", 0)):
        seed_db(nodes=[_row(watch=watch)])

        assert mesh(["status", "--detail", "full"], **{_NODE: "stale"}).exit_code == code


def test_no_fail_on_offline_covers_a_stale_critical_node(
    mesh: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_row(watch="critical")])

    assert mesh([*_STATUS, "--no-fail-on-offline"], **{_NODE: "stale"}).exit_code == 0


# --- output -------------------------------------------------------------------------------


@pytest.mark.parametrize("argv", [["status", "--source", "loranet"], ["health", "--no-fetch"]])
def test_json_names_the_level_only_when_some_node_has_one(
    mesh: Callable[..., Result],
    seed_db: Callable[..., Path],
    fleets_file: Path,
    argv: list[str],
) -> None:
    def levels() -> list[object]:
        nodes = json.loads(mesh([*argv, "--json"]).stdout)["nodes"]
        return [node.get("watch", "absent") for node in nodes]

    seed_db(nodes=[_row(fleet="friends"), _row("deadbe02", watch="critical"), _row("deadbe03")])
    assert levels() == ["quiet", "critical", "normal"]

    seed_db(nodes=[_row(watch="critical"), _row("deadbe02")])
    assert levels() == ["critical", "normal"]

    seed_db(nodes=[_row(fleet="town"), _row("deadbe02", watch="normal"), _row("deadbe03")])
    assert levels() == ["absent"] * 3


def test_the_detailed_health_names_the_level(
    mesh: Callable[..., Result], seed_db: Callable[..., Path], fleets_file: Path
) -> None:
    seed_db(
        nodes=[
            _row(fleet="hilltops"),
            _row("deadbe02", fleet="town"),
            _row("deadbe03", watch="quiet"),
        ]
    )

    assert "fleet hilltops  watch critical" in mesh(["health", "--no-fetch", _NODE]).stdout
    assert "watch" not in mesh(["health", "--no-fetch", "deadbe02"]).stdout
    assert "watch quiet" in mesh(["health", "--no-fetch", "deadbe03"]).stdout


@pytest.mark.parametrize("command", ["health", "status"])
@pytest.mark.parametrize(("fleet", "uplinked"), [("town", [_NODE]), ("friends", [])])
def test_a_quiet_nodes_traffic_makes_no_other_node_important(
    mesh: Callable[..., Result],
    seed_db: Callable[..., Path],
    fleets_file: Path,
    env: dict[str, str],
    command: str,
    fleet: str,
    uplinked: list[str],
) -> None:
    seed_db(nodes=[_row(fleet=fleet), _row("deadbe02")])
    now = time.time()
    hour = int(now) - int(now) % HOUR_SECONDS
    heard = HourBucket(hour, receptions=30, gateways={"deadbe02": 30})
    store = HistoryStore(Path(env["MESHPROVISION_CACHE_DIR"]) / HISTORY_DIRNAME)
    store.update(
        NodeId.from_hex(_NODE),
        lambda old: NodeHistory(node=old.node, fetched_at=now, hours=(heard,)),
    )
    argv = {
        "health": ["health", "--no-fetch", "deadbe02", "--json"],
        "status": ["status", "--detail", "full", "--json"],
    }[command]

    nodes = json.loads(mesh(argv, **{_NODE: "online", "deadbe02": "online"}).stdout)["nodes"]

    (node,) = [node for node in nodes if node["node_id"] == "deadbe02"]
    assert node.get("health", node)["importance"]["uplinked"] == uplinked


# --- a fleet's level that is not known --------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["fleets: [", "version: 2\n", "fleets: {town: }"], ids=["yaml", "version", "undefined"]
)
def test_a_warning_says_the_level_is_not_known_either(
    mesh: Callable[..., Result], seed_db: Callable[..., Path], fleets_file: Path, text: str
) -> None:
    fleets_file.write_text(text, encoding="utf-8")
    seed_db(nodes=[_row(fleet="friends")])

    result = mesh(_STATUS, **{_NODE: "offline"})

    assert result.exit_code == 7
    assert "watched as normal unless" in " ".join(result.stderr.split())


def test_a_fleet_whose_settings_do_not_load_keeps_its_level(
    mesh: Callable[..., Result], seed_db: Callable[..., Path], fleets_file: Path
) -> None:
    fleets_file.write_text(
        "fleets: {mobile: {watch: quiet, set: {device: {role: NO_SUCH_ROLE}}}}\n",
        encoding="utf-8",
    )
    seed_db(nodes=[_row(fleet="mobile")])

    result = mesh(_STATUS, **{_NODE: "offline"})

    assert result.exit_code == 0
    assert "settings of fleet mobile" in result.stderr
    assert "watched as" not in result.stderr


def test_a_fleets_level_needs_no_template(
    mesh: Callable[..., Result],
    seed_db: Callable[..., Path],
    fleets_file: Path,
    env: dict[str, str],
) -> None:
    Path(env["MESHPROVISION_TEMPLATE_PATH"]).unlink()
    seed_db(nodes=[_row(fleet="friends"), _row("deadbe02", fleet="unknown")])

    result = mesh(_STATUS, **{_NODE: "offline", "deadbe02": "online"})

    assert result.exit_code == 0, result.stderr
    assert "watched as normal unless" in " ".join(result.stderr.split())


# --- mesh fleet set --no-watch ------------------------------------------------------------------


def _cells(env: dict[str, str], runner: CliRunner) -> dict[str, tuple[str, str]]:
    nodes = json.loads(invoke(runner, ["db", "list", "--json"], env).stdout)["nodes"]
    return {node["node_id"]: (node["fleet"], node["watch"]) for node in nodes}


def test_no_watch_empties_the_cell_and_nothing_else(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[_row(fleet="friends", watch="critical"), _row("deadbe02")])

    argv = ["fleet", "set", _NODE, "deadbe02", "--no-watch", "--yes", "--json"]
    result = invoke(runner, argv, env)

    assert result.exit_code == 0, result.stderr
    assert "Set no watch level on !deadbe01." in result.stderr
    assert "Already so: !deadbe02." in result.stderr
    assert [node["changed"] for node in json.loads(result.stdout)["nodes"]] == [True, False]
    assert _cells(env, runner) == {_NODE: ("friends", ""), "deadbe02": ("", "")}


def test_no_watch_goes_with_a_fleet_but_not_with_watch(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[_row(watch="quiet")])
    before = db_fingerprint(path)
    argv = ["fleet", "set", _NODE, "--no-watch", "--yes"]

    refused = invoke(runner, [*argv, "--watch", "critical"], env)

    assert refused.exit_code == 2
    assert "not both" in refused.stderr
    assert db_fingerprint(path) == before
    assert invoke(runner, [*argv, "--fleet", "town"], env).exit_code == 0
    assert _cells(env, runner) == {_NODE: ("town", "")}


# --- mesh fleet add's warning ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("argv", "warned", "stale"),
    [
        (["--fleet", "town"], True, False),
        (["--fleet", "unknown"], True, False),
        (["--fleet", "hilltops"], True, True),
        (["--fleet", "town", "--watch", "critical"], True, True),
        (["--fleet", "friends"], False, False),
        (["--fleet", "town", "--watch", "quiet"], False, False),
        (["--fleet", "friends", "--watch", "normal"], True, False),
    ],
)
def test_add_warns_of_the_exit_codes_the_level_gives(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    fleets_file: Path,
    argv: list[str],
    warned: bool,
    stale: bool,
) -> None:
    seed_db(nodes=[])

    result = invoke(runner, ["fleet", "add", _NODE, *argv, "--yes"], env)

    text = " ".join(result.stderr.split())
    assert result.exit_code == 0, text
    assert ("mesh status and mesh health exit 7" in text) is warned
    assert ("or only stale" in text) is stale
    assert ("never changes the exit code" in text) is not warned

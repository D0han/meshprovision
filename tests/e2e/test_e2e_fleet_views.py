"""``mesh status``, ``mesh health`` and ``mesh db list`` by fleet."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.cli import status as status_cli
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import ManagementMode
from tests.conftest import WIDE_TERMINAL_COLUMNS
from tests.e2e.conftest import db_fingerprint, invoke
from tests.unit.conftest import edit_ods_cell

if TYPE_CHECKING:
    from collections.abc import Callable

    import respx
    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_FLEETS = """\
version: 1
fleets:
  town: {set: {device: {node_info_broadcast_secs: 21600}, lora: {modem_preset: SHORT_FAST}}}
  hills: {set: {device: {node_info_broadcast_secs: 43200}}}
  friends: {manage: false}
  empty: {}
"""

_NAMES = {
    "deadbe01": "town",
    "deadbe02": "hills",
    "deadbe03": "friends",
    "deadbe04": "",
}


def _node(node_id: str, fleet: str, **cells: Any) -> NodeRecord:
    observed = fleet == "friends"
    return NodeRecord(
        node_id=node_id,
        short_name=f"EX{node_id[-1]}",
        long_name=f"Example {node_id[-1]}",
        role="CLIENT",
        management=ManagementMode.OBSERVED if observed else ManagementMode.TEMPLATE,
        fleet=fleet,
        **cells,
    )


@pytest.fixture
def fleets_file(env: dict[str, str]) -> Path:
    path = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    path.write_text(_FLEETS, encoding="utf-8")
    return path


@pytest.fixture
def four_nodes(seed_db: Callable[..., Path]) -> Path:
    return seed_db(nodes=[_node(node_id, fleet) for node_id, fleet in _NAMES.items()])


@pytest.fixture
def mesh(
    runner: CliRunner, env: dict[str, str], mock_sources: Callable[..., respx.MockRouter]
) -> Callable[..., Result]:
    """Run a command with every node heard a minute ago."""

    def _run(*argv: str) -> Result:
        recent = int(time.time()) - 60
        with mock_sources(nodes={node: {"seenBy": {"gw1": recent}} for node in _NAMES}):
            return invoke(runner, list(argv), {**env, "COLUMNS": WIDE_TERMINAL_COLUMNS})

    return _run


_COMMANDS = (["status", "--source", "loranet"], ["health", "--no-fetch"])
_ALL = (*_COMMANDS, ["db", "list"])


def _nodes(result: Result) -> list[dict[str, Any]]:
    assert result.exit_code == 0, result.stderr
    nodes: list[dict[str, Any]] = json.loads(result.stdout)["nodes"]
    return nodes


# --- each node's own settings ---------------------------------------------------------


@pytest.mark.parametrize("argv", _COMMANDS)
def test_each_fleet_has_its_own_interval_and_preset(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    before = db_fingerprint(four_nodes)
    result = mesh(*argv, "--json")

    found = {
        node["node_id"]: (
            node["fleet"],
            node["expected_interval_source"],
            node["expected_interval_seconds"],
            node["stale_after_seconds"],
            node["modem_preset"],
        )
        for node in _nodes(result)
    }
    assert found == {
        "deadbe01": ("town", "template", 21600, 48600, "SHORT_FAST"),
        "deadbe02": ("hills", "template", 43200, 97200, "LONG_FAST"),
        "deadbe03": ("friends", "role", 10800, 24300, None),
        "deadbe04": (None, "template", 10800, 24300, "LONG_FAST"),
    }
    assert "fleet" not in result.stderr
    assert db_fingerprint(four_nodes) == before


# --- the column -----------------------------------------------------------------------


def _shown(result: Result) -> str:
    return result.stdout + result.stderr


@pytest.mark.parametrize("argv", _ALL)
def test_the_table_has_the_column_when_a_row_has_a_fleet(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    text = _shown(mesh(*argv))

    assert "Fleet" in text
    assert all(name in text for name in ("town", "hills", "friends"))


def test_the_health_table_makes_room_for_the_column(
    runner: CliRunner, env: dict[str, str], four_nodes: Path, fleets_file: Path
) -> None:
    text = invoke(runner, ["health", "--no-fetch"], {**env, "COLUMNS": "130"}).stdout

    assert "Fleet" in text
    assert "relay" not in text


def test_the_brief_status_table_has_no_fleet_column(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path
) -> None:
    text = _shown(mesh("status", "--source", "loranet", "--detail", "brief"))

    assert "EX1" in text
    assert "Fleet" not in text


@pytest.mark.parametrize("argv", _ALL)
def test_no_row_with_a_fleet_shows_no_trace_of_one(
    mesh: Callable[..., Result], seed_db: Callable[..., Path], fleets_file: Path, argv: list[str]
) -> None:
    fleets_file.write_text("fleets: [", encoding="utf-8")  # not even that it does not load
    seed_db(nodes=[_node("deadbe04", "")])

    result = mesh(*argv)

    assert result.exit_code == 0
    assert "leet" not in _shown(result)
    if argv[0] != "db":
        assert "fleet" not in _nodes(mesh(*argv, "--json"))[0]


@pytest.mark.parametrize("argv", _ALL)
def test_the_column_escapes_what_a_terminal_would_act_on(
    mesh: Callable[..., Result], seed_db: Callable[..., Path], fleets_file: Path, argv: list[str]
) -> None:
    path = seed_db(nodes=[_node("deadbe01", "")])
    edit_ods_cell(path, "Nodes", "fleet", 2, "hill\u202etops")

    text = _shown(mesh(*argv))

    assert "Fleet" in text
    assert "\u202e" not in text


def test_the_detailed_health_names_the_fleet(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path
) -> None:
    assert "fleet hills" in mesh("health", "--no-fetch", "deadbe02").stdout
    assert "fleet" not in mesh("health", "--no-fetch", "deadbe04").stdout


# --- --fleet --------------------------------------------------------------------------


@pytest.mark.parametrize("argv", _ALL)
def test_fleet_can_be_repeated(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    nodes = _nodes(mesh(*argv, "--fleet", "friends", "--fleet", "TOWN", "--json"))

    assert [node["node_id"] for node in nodes] == ["deadbe01", "deadbe03"]


@pytest.mark.parametrize("argv", _ALL)
def test_a_repeated_fleet_is_named_once(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    text = " ".join(_shown(mesh(*argv, "--fleet", "empty", "--fleet", "EMPTY")).split())

    assert "in fleet empty" in text
    assert "empty, empty" not in text


@pytest.mark.parametrize("argv", _ALL)
def test_an_unknown_fleet_is_refused_naming_the_known_ones(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    result = mesh(*argv, "--fleet", "twon")

    assert result.exit_code == 2
    assert "'twon'" in result.stderr
    assert "empty, friends, hills, town" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize("argv", _ALL)
def test_a_fleet_without_nodes_is_an_empty_report(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    result = mesh(*argv, "--fleet", "empty")

    assert result.exit_code == 0
    assert "fleet empty" in _shown(result)
    assert "in the database" not in _shown(result)
    assert "mesh adopt" not in _shown(result)
    assert _nodes(mesh(*argv, "--fleet", "empty", "--json")) == []


@pytest.mark.parametrize("argv", [["status", "--node", "deadbe01"], ["health", "deadbe01"]])
def test_a_node_and_a_fleet_do_not_go_together(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    result = mesh(*argv, "--fleet", "hills")

    assert result.exit_code == 2
    assert "--fleet" in result.stderr


def test_only_db_list_shows_a_fleets_archived_nodes(
    mesh: Callable[..., Result], seed_db: Callable[..., Path], fleets_file: Path
) -> None:
    when = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)
    seed_db(nodes=[_node("deadbe01", "town", archived_at=when), _node("deadbe02", "town")])

    assert len(_nodes(mesh("db", "list", "--fleet", "town", "--json"))) == 2
    for argv in _COMMANDS:
        assert len(_nodes(mesh(*argv, "--fleet", "town", "--json"))) == 1


# --- a fleet no file explains -----------------------------------------------------------


@pytest.mark.parametrize("argv", _ALL)
def test_a_missing_file_is_a_warning(
    mesh: Callable[..., Result], four_nodes: Path, env: dict[str, str], argv: list[str]
) -> None:
    result = mesh(*argv, "--fleet", "town", "--json")

    expected = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    assert [node["fleet"] for node in _nodes(result)] == ["town"]
    assert result.stderr.count("warning:") == 1
    assert f"There is no {expected}" in result.stderr
    assert "'town'" in result.stderr


@pytest.mark.parametrize("argv", _ALL)
def test_an_undefined_fleet_is_a_warning(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    fleets_file.write_text("fleets: {town: {}, friends: {}}\n", encoding="utf-8")

    result = mesh(*argv, "--json")

    assert [node["fleet"] or "" for node in _nodes(result)] == list(_NAMES.values())
    assert result.stderr.count("warning:") == 1
    assert "'hills'" in result.stderr
    assert "'town'" not in result.stderr


@pytest.mark.parametrize("options", [[], ["--fleet", "town"]])
@pytest.mark.parametrize("argv", _ALL)
def test_a_file_that_does_not_load_is_one_warning(
    mesh: Callable[..., Result],
    four_nodes: Path,
    fleets_file: Path,
    argv: list[str],
    options: list[str],
) -> None:
    fleets_file.write_text("fleets: {town: {nmaes: manual}}\n", encoding="utf-8")

    result = mesh(*argv, *options, "--json")

    assert _nodes(result)[0]["fleet"] == "town"
    assert result.stderr.count("warning:") == 1
    assert "nmaes" in result.stderr


@pytest.mark.parametrize("argv", _COMMANDS)
def test_one_fleets_bad_settings_leave_the_others_alone(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    fleets_file.write_text(
        _FLEETS.replace("node_info_broadcast_secs: 21600", "role: NO_SUCH_ROLE"), encoding="utf-8"
    )

    result = mesh(*argv, "--json")

    assert [node["expected_interval_seconds"] for node in _nodes(result)] == [
        10800,
        43200,
        10800,
        10800,
    ]
    assert result.stderr.count("warning:") == 1
    assert "fleet town" in result.stderr


@pytest.mark.parametrize("argv", _COMMANDS)
def test_bad_settings_of_a_fleet_no_reported_node_is_in_are_not_mentioned(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, argv: list[str]
) -> None:
    text = _FLEETS.replace("empty: {}", "empty: {set: {device: {role: NO_SUCH_ROLE}}}")
    fleets_file.write_text(text, encoding="utf-8")

    result = mesh(*argv, "--json")

    assert len(_nodes(result)) == 4
    assert "warning:" not in result.stderr


@pytest.mark.parametrize("options", [[], ["--fleet", "town"]])
def test_what_is_used_instead_is_not_glued_to_the_reason(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path, options: list[str]
) -> None:
    fleets_file.write_text("version: 2\n", encoding="utf-8")

    text = " ".join(mesh("health", "--no-fetch", *options, "--json").stderr.split())

    assert text.count("the nodes in a fleet are judged with the template's own settings") == 1
    assert text.index("the nodes in a fleet are judged") < text.index("Hint:")


def test_an_undefined_fleet_does_not_hide_another_ones_bad_settings(
    mesh: Callable[..., Result], four_nodes: Path, fleets_file: Path
) -> None:
    fleets_file.write_text(
        "fleets: {town: {set: {device: {role: NO_SUCH_ROLE}}}, friends: {}}\n", encoding="utf-8"
    )

    stderr = mesh("health", "--no-fetch", "--json").stderr

    assert stderr.count("warning:") == 2
    assert "'hills'" in stderr
    assert "settings of fleet town" in stderr


def test_only_a_report_that_judges_nodes_says_by_what(
    mesh: Callable[..., Result], four_nodes: Path
) -> None:
    assert "judged" in mesh("health", "--no-fetch", "--json").stderr
    listed = mesh("db", "list", "--json").stderr
    assert "warning:" in listed
    assert "judged" not in listed
    assert "watched" not in listed


# --- --watch ----------------------------------------------------------------------------


def test_a_watch_warns_once_and_outlives_its_fleets_last_row(
    mesh: Callable[..., Result],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_db(nodes=[_node("deadbe01", "town")])
    polls: list[float] = []

    def _sleep(seconds: float) -> None:
        polls.append(seconds)
        if len(polls) == 2:
            seed_db(nodes=[_node("deadbe01", "")])
        if len(polls) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(status_cli.time, "sleep", _sleep)

    result = mesh("status", "--source", "loranet", "--fleet", "town", "--watch")

    assert result.exit_code == 0, result.stderr
    assert len(polls) == 3
    assert result.stderr.count("There is no ") == 1
    assert "No active nodes in fleet town" in result.stdout

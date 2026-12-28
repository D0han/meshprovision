"""``mesh fleet firmware``: which nodes run an older build of the nightly fork."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.errors import ExitCode
from tests.conftest import WIDE_TERMINAL_COLUMNS
from tests.e2e.conftest import db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_OLD = "2.8.4.2612171045"
_NEW = "2.8.4.2612262108"
_UPSTREAM = "2.8.4.9634bd4"


@pytest.fixture
def mixed(seed_db: Callable[..., Path]) -> Path:
    return seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                short_name="EX1",
                long_name="Example 1",
                fleet="hills",
                build_env="seeed_solar-tiny-router-gps",
                firmware_version=_OLD,
                bootloader_version="2.6.3",
            ),
            NodeRecord(
                node_id="deadbe02",
                fleet="town",
                build_env="heltec-v4-ota-hub",
                firmware_version=_NEW,
            ),
            NodeRecord(node_id="deadbe03", build_env="rak4631", firmware_version=_UPSTREAM),
            NodeRecord(node_id="deadbe04"),
            NodeRecord(
                node_id="deadbe05",
                fleet="retired",
                firmware_version="2.8.4.2612281054",
                archived_at=datetime(2026, 11, 2, tzinfo=UTC),
            ),
        ]
    )


@pytest.fixture
def firmware(runner: CliRunner, env: dict[str, str]) -> Callable[..., Result]:
    def _run(*argv: str) -> Result:
        wide = {**env, "COLUMNS": WIDE_TERMINAL_COLUMNS}
        return invoke(runner, ["fleet", "firmware", *argv], wide)

    return _run


def _document(result: Result) -> dict[str, Any]:
    assert result.exit_code == 0, result.stderr
    document: dict[str, Any] = json.loads(result.stdout)
    # The sheet keeps its rows sorted by name; the tests read them by id.
    return {**document, "nodes": sorted(document["nodes"], key=lambda node: node["node_id"])}


def _cells(result: Result) -> dict[str, list[str]]:
    lines = [line.split() for line in result.stderr.splitlines()]
    return {cells[0]: cells[1:] for cells in lines if cells and cells[0].startswith("deadbe")}


def test_json_reports_every_active_node(firmware: Callable[..., Result], mixed: Path) -> None:
    before = db_fingerprint(mixed)

    document = _document(firmware("--json"))

    keys = (
        "node_id",
        "short_name",
        "long_name",
        "fleet",
        "build_env",
        "firmware_version",
        "origin",
        "bootloader_version",
        "lora_ota",
        "behind",
    )
    rows = (
        (
            "deadbe01",
            "EX1",
            "Example 1",
            "hills",
            "seeed_solar-tiny-router-gps",
            _OLD,
            "fork",
            "2.6.3",
            "node",
            True,
        ),
        ("deadbe02", "", "", "town", "heltec-v4-ota-hub", _NEW, "fork", "", "hub", False),
        ("deadbe03", "", "", "", "rak4631", _UPSTREAM, "upstream", "", "none", None),
        ("deadbe04", "", "", "", "", "", "unknown", "", "unknown", None),
    )
    assert document == {
        "latest_version": _NEW,
        "latest_source": "database",
        "nodes": [dict(zip(keys, row, strict=True)) for row in rows],
    }
    assert db_fingerprint(mixed) == before


@pytest.mark.usefixtures("mixed")
def test_the_table_and_its_summary(firmware: Callable[..., Result]) -> None:
    result = firmware()

    assert result.exit_code == 0
    assert result.stdout == ""
    assert _cells(result) == {
        "deadbe01": [
            "EX1",
            "hills",
            "seeed_solar-tiny-router-gps",
            _OLD,
            "fork",
            "2.6.3",
            "node",
            "yes",
        ],
        "deadbe02": ["-", "town", "heltec-v4-ota-hub", _NEW, "fork", "-", "hub", "no"],
        "deadbe03": ["-", "-", "rak4631", _UPSTREAM, "upstream", "-", "none", "-"],
        "deadbe04": ["-", "-", "-", "unknown", "unknown", "-", "unknown", "-"],
    }
    assert f"1 of 2 fork node(s) behind {_NEW}, the newest in the database." in result.stderr


@pytest.mark.usefixtures("mixed")
def test_a_filter_keeps_the_newest_of_the_whole_database(firmware: Callable[..., Result]) -> None:
    document = _document(firmware("--fleet", "hills", "--json"))

    assert document["latest_version"] == _NEW
    assert [(node["node_id"], node["behind"]) for node in document["nodes"]] == [("deadbe01", True)]


@pytest.mark.usefixtures("mixed")
def test_the_filter_repeats_and_drops_the_archived(firmware: Callable[..., Result]) -> None:
    both = _document(firmware("--fleet", "hills", "--fleet", "TOWN", "--json"))
    retired = firmware("--fleet", "retired")

    assert [node["node_id"] for node in both["nodes"]] == ["deadbe01", "deadbe02"]
    assert retired.exit_code == 0
    assert "No active nodes in fleet retired." in retired.stderr


@pytest.mark.usefixtures("mixed")
def test_an_unknown_fleet_is_refused_naming_the_known(firmware: Callable[..., Result]) -> None:
    result = firmware("--fleet", "valley", "--json")

    assert result.exit_code == ExitCode.CONFIG
    assert result.stdout == ""
    assert "Known fleets: hills, retired, town." in result.stderr


@pytest.mark.usefixtures("mixed")
def test_a_given_latest(firmware: Callable[..., Result]) -> None:
    document = _document(firmware("--latest", " v2.8.4.2612281054 ", "--json"))
    text = firmware("--latest", "2.8.4.2612281054")

    assert document["latest_version"] == "2.8.4.2612281054"
    assert document["latest_source"] == "option"
    assert [node["behind"] for node in document["nodes"]] == [True, True, None, None]
    assert "2 of 2 fork node(s) behind 2.8.4.2612281054 (--latest)." in text.stderr
    assert "newer fork version" not in text.stderr


@pytest.mark.usefixtures("mixed")
def test_a_latest_older_than_a_node_is_warned_of(firmware: Callable[..., Result]) -> None:
    result = firmware("--latest", _OLD, "--json")

    assert [node["behind"] for node in _document(result)["nodes"]] == [False, False, None, None]
    assert f"newer fork version than --latest {_OLD}: !deadbe02" in result.stderr


@pytest.mark.usefixtures("mixed")
@pytest.mark.parametrize("latest", [_UPSTREAM, "2.8.4", "2612262108", "newest", "", "\x1b[31m"])
def test_a_latest_that_is_no_fork_version_is_a_usage_error(
    firmware: Callable[..., Result], latest: str
) -> None:
    result = firmware("--latest", latest)

    assert result.exit_code == ExitCode.CONFIG
    assert "not a version of the fork" in result.stderr
    assert "\x1b" not in result.stderr


@pytest.mark.usefixtures("mixed")
def test_a_fleet_the_file_does_not_define_is_a_warning(
    firmware: Callable[..., Result], env: dict[str, str]
) -> None:
    """Only for the active nodes: the archived one's fleet is not mentioned."""
    path = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    path.write_text("version: 1\nfleets: {hills: {}, spare: {}}\n", encoding="utf-8")

    result = firmware()
    spare = firmware("--fleet", "spare")

    assert result.exit_code == 0
    assert "does not define fleet 'town' (1 node(s))." in result.stderr
    assert "retired" not in result.stderr
    assert spare.exit_code == 0
    assert "No active nodes in fleet spare." in spare.stderr


def test_without_a_fork_version_nothing_is_compared(
    firmware: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", firmware_version=_UPSTREAM)])

    result = firmware()
    document = _document(firmware("--json"))

    assert result.exit_code == 0
    assert "None of these nodes has a fork version recorded: nothing to compare." in result.stderr
    assert "Fleet" not in result.stderr
    assert (document["latest_version"], document["latest_source"]) == (None, None)


def test_an_empty_database(firmware: Callable[..., Result], seed_db: Callable[..., Path]) -> None:
    seed_db(nodes=[])

    result = firmware()

    assert result.exit_code == 0
    assert "No active nodes found." in result.stderr
    assert _document(firmware("--json"))["nodes"] == []


def test_recorded_text_is_escaped(
    firmware: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    """The names, build and versions may be typed by hand or come from a device."""
    evil = "a\u202eb"
    seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                short_name=evil,
                fleet=evil,
                build_env=evil,
                firmware_version=evil,
                bootloader_version=evil,
            )
        ]
    )

    result = firmware()

    assert result.exit_code == 0
    assert "\u202e" not in result.stderr
    [cells] = _cells(result).values()
    assert cells == [
        "a\\u202eb",
        "a\\u202eb",
        "a\\u202eb",
        "a\\u202eb",
        "unknown",
        "a\\u202eb",
        "none",
        "-",
    ]

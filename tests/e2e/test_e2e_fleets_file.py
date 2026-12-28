"""``fleets.yaml`` in ``mesh template validate``, ``mesh db verify`` and ``mesh fleet list``."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import ManagementMode
from tests.conftest import EXAMPLE_TEMPLATE, WIDE_TERMINAL_COLUMNS
from tests.e2e.conftest import db_fingerprint, invoke
from tests.unit.conftest import edit_ods_cell

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

pytestmark = pytest.mark.e2e

_WHEN = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)

_FLEETS = """\
version: 1
fleets:
  pocket:
    set:
      short_name_pattern: "EX{n}{n}"
      long_name_pattern: "Example Mobile {n}{n}"
  hilltops:
    names: manual
    watch: critical
    set: {device: {role: ROUTER_LATE}}
  friends: {manage: false, watch: quiet}
"""


@pytest.fixture
def fleets_file(env: dict[str, str]) -> Path:
    path = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")
    path.write_text(_FLEETS, encoding="utf-8")
    return path


def _json(runner: CliRunner, argv: list[str], env: dict[str, str]) -> dict[str, Any]:
    result = invoke(runner, [*argv, "--json"], env)
    assert result.exit_code == 0, result.stderr
    document = json.loads(result.stdout)
    assert isinstance(document, dict)
    return document


# --- mesh template validate -------------------------------------------------------


def test_validate_without_a_file_has_no_fleets(runner: CliRunner, env: dict[str, str]) -> None:
    result = invoke(runner, ["template", "validate"], env)
    document = _json(runner, ["template", "validate"], env)

    assert result.exit_code == 0
    assert "leets" not in result.stderr
    assert (document["fleets_path"], document["fleets"]) == (None, [])


def test_validate_reports_every_fleet(
    runner: CliRunner, env: dict[str, str], fleets_file: Path
) -> None:
    result = invoke(runner, ["template", "validate"], env)
    document = _json(runner, ["template", "validate"], env)

    assert result.exit_code == 0
    assert f"Fleets OK: {fleets_file} (pocket, hilltops, friends)" in result.stderr
    assert document["fleets_path"] == str(fleets_file)
    assert document["fleets"] == [
        {
            "fleet": "pocket",
            "managed": True,
            "names": "pattern",
            "watch": "normal",
            "short_name_pattern": "EX{n}{n}",
            "long_name_pattern": "Example Mobile {n}{n}",
            "warnings": [],
        },
        {
            "fleet": "hilltops",
            "managed": True,
            "names": "manual",
            "watch": "critical",
            "short_name_pattern": None,
            "long_name_pattern": None,
            "warnings": [],
        },
        {
            "fleet": "friends",
            "managed": False,
            "names": None,
            "watch": "quiet",
            "short_name_pattern": None,
            "long_name_pattern": None,
            "warnings": [],
        },
    ]


def test_validate_of_a_file_that_names_no_fleet(
    runner: CliRunner, env: dict[str, str], fleets_file: Path
) -> None:
    fleets_file.write_text("version: 1\n", encoding="utf-8")

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 0
    assert f"Fleets OK: {fleets_file} (no fleet in it)" in result.stderr


@pytest.mark.parametrize("as_json", [False, True])
def test_validate_refuses_a_fleet_that_makes_a_wrong_template(
    runner: CliRunner, env: dict[str, str], fleets_file: Path, as_json: bool
) -> None:
    """The last fleet: every one is checked, not just the first."""
    text = _FLEETS + "  valley: {set: {lora: {modem_preset: long_fsat}}}\n"
    fleets_file.write_text(text, encoding="utf-8")

    result = invoke(runner, ["template", "validate", *(["--json"] if as_json else [])], env)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert f"{fleets_file}, fleet valley: lora.modem_preset" in result.stderr


def test_validate_refuses_an_admin_list_of_a_fleets_own(
    runner: CliRunner, env: dict[str, str], fleets_file: Path
) -> None:
    fleets_file.write_text("fleets: {pocket: {set: {admin_nodes: [A]}}}\n", encoding="utf-8")

    result = invoke(runner, ["template", "validate"], env)

    assert result.exit_code == 2
    assert "admin_nodes cannot be set for one fleet" in result.stderr


def test_a_fleets_warning_names_it_and_the_templates_own_is_not_repeated(
    runner: CliRunner,
    env: dict[str, str],
    fleets_file: Path,
    write_template: Callable[..., Path],
) -> None:
    write_template(enabled_options=["not_a_real_module"])
    fleets_file.write_text(
        "fleets: {pocket: {set: {device: {role: CLIENT_HIDDEN}}}}\n", encoding="utf-8"
    )

    result = invoke(runner, ["template", "validate"], env)
    document = _json(runner, ["template", "validate"], env)

    assert result.exit_code == 0
    assert result.stderr.count("not_a_real_module") == 1
    assert "warning: fleet pocket: device.role CLIENT_HIDDEN never sends" in result.stderr
    [entry] = document["fleets"]
    assert [warning["code"] for warning in entry["warnings"]] == ["role_never_announces"]
    assert [warning["code"] for warning in document["warnings"]] == ["unknown_option"]


# --- mesh db verify ---------------------------------------------------------------


def _fleet_problems(document: dict[str, Any]) -> list[dict[str, Any]]:
    return [problem for problem in document["problems"] if "fleet" in problem["kind"]]


@pytest.fixture
def mixed_db(seed_db: Callable[..., Path]) -> Path:
    return seed_db(
        nodes=[
            NodeRecord(node_id="deadbe01", fleet="valley"),
            NodeRecord(node_id="deadbe02", fleet="valley"),
            NodeRecord(node_id="deadbe03", fleet="friends", management=ManagementMode.TEMPLATE),
            NodeRecord(node_id="deadbe04", fleet="friends", management=ManagementMode.OBSERVED),
            NodeRecord(node_id="deadbe05", fleet="hilltops", management=ManagementMode.TEMPLATE),
            NodeRecord(node_id="deadbe06", management=ManagementMode.TEMPLATE),
            NodeRecord(node_id="deadbe07", fleet="retired", archived_at=_WHEN),
            NodeRecord(
                node_id="deadbe08",
                fleet="friends",
                management=ManagementMode.TEMPLATE,
                archived_at=_WHEN,
            ),
        ]
    )


def test_verify_warns_of_filled_fleet_cells_without_a_file(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(
        nodes=[
            NodeRecord(node_id="deadbe01"),
            NodeRecord(node_id="deadbe02", fleet="town"),
            NodeRecord(node_id="deadbe03", fleet="friends"),
            NodeRecord(node_id="deadbe04", fleet="town", archived_at=_WHEN),
        ]
    )
    edit_ods_cell(path, "Nodes", "fleet", 2, "Hill Tops")
    expected = Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml")

    [problem] = _fleet_problems(_json(runner, ["db", "verify"], env))

    assert (problem["kind"], problem["severity"]) == ("fleets_file_missing", "warning")
    assert (problem["sheet"], problem["ref"]) == ("Nodes", "deadbe01,deadbe02,deadbe03")
    assert f"3 active node(s) have a fleet, but there is no {expected}" in problem["message"]


def test_verify_says_nothing_of_the_file_when_no_active_node_has_a_fleet(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(
        nodes=[
            NodeRecord(node_id="deadbe01"),
            NodeRecord(node_id="deadbe02", fleet="town", archived_at=_WHEN),
        ]
    )

    assert _fleet_problems(_json(runner, ["db", "verify"], env)) == []


@pytest.mark.usefixtures("mixed_db")
def test_verify_warns_of_unknown_fleets_and_managed_nodes_of_an_unmanaged_one(
    runner: CliRunner, env: dict[str, str], fleets_file: Path
) -> None:
    found = _fleet_problems(_json(runner, ["db", "verify"], env))

    assert [(p["kind"], p["severity"], p["sheet"], p["ref"]) for p in found] == [
        ("unknown_fleet", "warning", "Nodes", "deadbe01,deadbe02"),
        ("managed_in_unmanaged_fleet", "warning", "Nodes", "deadbe03"),
    ]
    assert f"fleet 'valley' is not in {fleets_file}" in found[0]["message"]
    assert invoke(runner, ["db", "verify", "--strict"], env).exit_code == 4


def test_verify_reports_text_that_is_no_fleet_name_once(
    runner: CliRunner, env: dict[str, str], fleets_file: Path, seed_db: Callable[..., Path]
) -> None:
    del fleets_file
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01")])
    edit_ods_cell(path, "Nodes", "fleet", 2, "Hill Tops")

    document = _json(runner, ["db", "verify"], env)

    assert "unrecognized_value" in {problem["kind"] for problem in document["problems"]}
    assert _fleet_problems(document) == []


@pytest.mark.usefixtures("mixed_db")
def test_verify_goes_on_without_a_fleets_file_it_cannot_use(
    runner: CliRunner, env: dict[str, str], fleets_file: Path
) -> None:
    fleets_file.write_text("fleets: [", encoding="utf-8")

    result = invoke(runner, ["db", "verify"], env)
    found = _fleet_problems(_json(runner, ["db", "verify"], env))

    assert result.exit_code == 0
    assert f"Could not load the fleets for cross-checking: {fleets_file}" in result.stderr
    assert [(p["kind"], p["severity"]) for p in found] == [("fleets_unavailable", "warning")]


@pytest.mark.usefixtures("mixed_db", "fleets_file")
def test_verify_checks_the_fleets_also_without_a_usable_template(
    runner: CliRunner, env: dict[str, str]
) -> None:
    Path(env["MESHPROVISION_TEMPLATE_PATH"]).write_text("lora: 3\n", encoding="utf-8")

    kinds = [p["kind"] for p in _json(runner, ["db", "verify"], env)["problems"]]

    assert "template_unavailable" in kinds
    assert "unknown_fleet" in kinds


def test_the_shipped_examples_agree(
    runner: CliRunner, env: dict[str, str], fleets_file: Path, db_path: Path
) -> None:
    """The example database's fleets are all in the example fleets file."""
    root = Path(__file__).resolve().parents[2]
    shutil.copy2(root / "data" / "nodes_db.example.ods", db_path)
    shutil.copy2(EXAMPLE_TEMPLATE.with_name("fleets.example.yaml"), fleets_file)

    assert _fleet_problems(_json(runner, ["db", "verify"], env)) == []


@pytest.mark.parametrize("template", [".", "/"])
@pytest.mark.parametrize("argv", [["db", "verify"], ["fleet", "list"]])
def test_a_directory_as_the_template_path_is_no_crash(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    template: str,
    argv: list[str],
) -> None:
    """The environment variable, unlike --template-path, may name a directory."""
    seed_db(nodes=[NodeRecord(node_id="deadbe01", fleet="hilltops")])
    monkeypatch.chdir(tmp_path)
    env["MESHPROVISION_TEMPLATE_PATH"] = template

    result = invoke(runner, argv, env)

    assert result.exit_code == 0, result.output
    assert result.exception is None


# --- mesh fleet list --------------------------------------------------------------


@pytest.mark.usefixtures("mixed_db")
def test_list_adds_what_the_file_says(
    runner: CliRunner, env: dict[str, str], fleets_file: Path
) -> None:
    document = _json(runner, ["fleet", "list"], env)

    assert document["fleets_path"] == str(fleets_file)
    keys = ("fleet", "managed", "names", "watch", "active", "archived")
    assert [tuple(entry[key] for key in keys) for entry in document["fleets"]] == [
        ("friends", False, None, "quiet", 2, 1),
        ("hilltops", True, "manual", "critical", 1, 0),
        ("pocket", True, "pattern", "normal", 0, 0),
        ("retired", None, None, None, 0, 1),
        ("valley", None, None, None, 2, 0),
    ]
    assert set(document["no_fleet"]) == {"active", "archived", "watch_set"}


def test_list_prints_what_the_file_says(
    runner: CliRunner, env: dict[str, str], fleets_file: Path, mixed_db: Path
) -> None:
    before = db_fingerprint(mixed_db)

    result = invoke(runner, ["fleet", "list"], {**env, "COLUMNS": WIDE_TERMINAL_COLUMNS})

    assert result.exit_code == 0
    rows = {
        cells[0]: cells[1:]
        for line in result.stderr.splitlines()
        if (cells := line.split()) and len(cells) > 2
    }
    assert rows["friends"] == ["no", "-", "quiet", "2", "1", "-"]
    assert rows["hilltops"] == ["yes", "manual", "critical", "1", "0", "-"]
    assert rows["pocket"] == ["yes", "pattern", "normal", "0", "0", "-"]
    assert rows["valley"] == ["-", "-", "-", "2", "0", "-"]
    assert rows["(none)"] == ["-", "-", "-", "1", "0", "-"]
    assert f"Not in {fleets_file}: retired, valley" in result.stderr
    assert db_fingerprint(mixed_db) == before


def test_list_shows_the_files_fleets_for_an_empty_database(
    runner: CliRunner, env: dict[str, str], fleets_file: Path, seed_db: Callable[..., Path]
) -> None:
    del fleets_file
    seed_db(nodes=[])

    result = invoke(runner, ["fleet", "list"], env)

    assert "hilltops" in result.stderr
    assert "No nodes found" not in result.stderr
    assert "Not in " not in result.stderr


@pytest.mark.usefixtures("mixed_db")
def test_list_fails_on_a_fleets_file_it_cannot_use(
    runner: CliRunner, env: dict[str, str], fleets_file: Path
) -> None:
    fleets_file.write_text("fleets: {friends: {manage: maybe}}\n", encoding="utf-8")

    result = invoke(runner, ["fleet", "list", "--json"], env)

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "fleets.friends.manage" in result.stderr

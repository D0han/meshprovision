"""``mesh fleet list``, ``add`` and ``set``: the database's fleet and watch cells."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.db import backups, locking, ods, ods_read
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import ManagementMode
from meshprovision.errors import ExitCode
from tests.conftest import WIDE_TERMINAL_COLUMNS
from tests.e2e.conftest import FakeMeshInterface, db_fingerprint, invoke
from tests.unit.conftest import add_ods_sheet, edit_ods_cell

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_WHEN = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)


def _records(env: dict[str, str]) -> dict[str, NodeRecord]:
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    return {row["node_id"]: NodeRecord.from_row(row) for row in loaded.nodes}


def _watch_set(critical: int = 0, normal: int = 0, quiet: int = 0) -> dict[str, int]:
    return {"critical": critical, "normal": normal, "quiet": quiet}


# --- list -------------------------------------------------------------------------


@pytest.fixture
def three_fleets(seed_db: Callable[..., Path]) -> Path:
    return seed_db(
        nodes=[
            NodeRecord(node_id="deadbe01", short_name="A1", fleet="hilltops", watch="critical"),
            NodeRecord(node_id="deadbe02", short_name="A2", fleet="hilltops"),
            NodeRecord(node_id="deadbe03", fleet="hilltops", watch="critical", archived_at=_WHEN),
            NodeRecord(node_id="deadbe04", fleet="friends", watch="quiet"),
            NodeRecord(node_id="deadbe05", watch="normal"),
            NodeRecord(node_id="deadbe06", archived_at=_WHEN),
            NodeRecord(node_id="deadbe07", fleet="retired", archived_at=_WHEN),
        ]
    )


@pytest.mark.usefixtures("three_fleets")
def test_list_json_counts_each_fleet(runner: CliRunner, env: dict[str, str]) -> None:
    result = invoke(runner, ["fleet", "list", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout) == {
        "fleets": [
            {
                "fleet": fleet,
                "managed": None,
                "names": None,
                "watch": None,
                "active": active,
                "archived": archived,
                "watch_set": watch_set,
            }
            for fleet, active, archived, watch_set in (
                ("friends", 1, 0, _watch_set(quiet=1)),
                ("hilltops", 2, 1, _watch_set(critical=1)),
                ("retired", 0, 1, _watch_set()),
            )
        ],
        "fleets_path": None,
        "no_fleet": {"active": 1, "archived": 1, "watch_set": _watch_set(normal=1)},
    }


def test_list_prints_a_table_and_writes_nothing(
    runner: CliRunner, env: dict[str, str], three_fleets: Path
) -> None:
    before = db_fingerprint(three_fleets)

    result = invoke(runner, ["fleet", "list"], {**env, "COLUMNS": WIDE_TERMINAL_COLUMNS})

    assert result.exit_code == 0
    assert result.stdout == ""
    rows = {
        cells[0]: cells[1:]
        for line in result.stderr.splitlines()
        if (cells := line.split()) and len(cells) > 2
    }
    assert rows["hilltops"] == ["2", "1", "1", "critical"]
    assert rows["friends"] == ["1", "0", "1", "quiet"]
    assert rows["retired"] == ["0", "1", "-"]
    assert rows["(none)"] == ["1", "1", "1", "normal"]
    assert db_fingerprint(three_fleets) == before


def test_list_of_an_empty_database(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[])

    result = invoke(runner, ["fleet", "list"], env)
    as_json = invoke(runner, ["fleet", "list", "--json"], env)

    assert result.exit_code == 0
    assert "No nodes found." in result.stderr
    assert json.loads(as_json.stdout) == {
        "fleets": [],
        "fleets_path": None,
        "no_fleet": {"active": 0, "archived": 0, "watch_set": _watch_set()},
    }


def test_list_shows_text_that_is_no_fleet_name_under_itself(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01"), NodeRecord(node_id="deadbe02")])
    edit_ods_cell(path, "Nodes", "fleet", 2, "Hill Tops")
    edit_ods_cell(path, "Nodes", "watch", 2, "paged")

    result = invoke(runner, ["fleet", "list", "--json"], env)

    assert result.exit_code == 0
    [entry] = json.loads(result.stdout)["fleets"]
    assert entry == {
        "fleet": "Hill Tops",
        "managed": None,
        "names": None,
        "watch": None,
        "active": 1,
        "archived": 0,
        "watch_set": _watch_set(),
    }
    assert "'Hill Tops' is not a fleet name" in result.stderr
    assert "'paged' is not one of critical, normal, quiet" in result.stderr


def test_the_table_escapes_what_a_terminal_would_act_on(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01")])
    edit_ods_cell(path, "Nodes", "fleet", 2, "hill\u202etops")

    result = invoke(runner, ["fleet", "list"], {**env, "COLUMNS": WIDE_TERMINAL_COLUMNS})

    assert result.exit_code == 0
    assert "\u202e" not in result.stderr


# --- add --------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [None, "n\n"], ids=["yes", "declined"])
def test_add_warns_what_other_commands_do_with_the_node(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], answer: str | None
) -> None:
    seed_db(nodes=[])
    Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml").write_text(
        "fleets: {friends: }", encoding="utf-8"
    )
    argv = ["fleet", "add", "deadbe0f", "--fleet", "friends"]
    argv = [*argv, "--yes"] if answer is None else ["--interactive", *argv]

    result = invoke(runner, argv, env, input=answer)

    text = " ".join(result.stderr.split())
    assert "While it was never heard, mesh status and mesh health exit 7" in text
    assert "will favorite !deadbe0f on every device that already holds it" in text
    assert "give fleet friends manage: false in fleets.yaml first" in text
    if answer is not None:
        assert text.index("exit 7") < text.index("Add !deadbe0f")
        assert _records(env) == {}


@pytest.mark.parametrize(
    ("text", "favorite"),
    [
        ("fleets: {friends: {manage: false}}", False),
        ("fleets: {friends: }", True),
        ("fleets: {others: }", False),
        ("fleets: [", True),
    ],
    ids=["observed-only", "managed", "not-defined", "broken-file"],
)
def test_add_warns_of_the_favorite_only_of_a_managed_fleet(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    text: str,
    favorite: bool,
) -> None:
    seed_db(nodes=[])
    Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml").write_text(
        text, encoding="utf-8"
    )

    result = invoke(runner, ["fleet", "add", "deadbe0f", "--fleet", "friends", "--yes"], env)

    assert result.exit_code == 0
    assert "exit 7" in result.stderr
    assert ("will favorite" in " ".join(result.stderr.split())) is favorite
    assert ("Not using the fleets file" in result.stderr) is (text == "fleets: [")
    assert _records(env)["deadbe0f"].fleet == "friends"


def test_add_help_names_the_same_side_effects(runner: CliRunner, env: dict[str, str]) -> None:
    text = " ".join(invoke(runner, ["fleet", "add", "--help"], env).stdout.split())

    assert "mesh status and mesh health exit 7" in text
    assert "it never changes their exit code" in text
    assert "favorites it" in text


def test_add_creates_an_observed_row_that_claims_nothing_it_does_not_know(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00")])
    backups_before = len(backups.list_backups(path))

    result = invoke(
        runner,
        [
            "fleet",
            "add",
            "!deadbe0f",
            "--fleet",
            "Friends",
            "--short-name",
            "EX1",
            "--long-name",
            "Example friend 1",
            "--watch",
            "QUIET",
            "--yes",
            "--json",
        ],
        env,
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout) == {
        "node_id": "deadbe0f",
        "short_name": "EX1",
        "long_name": "Example friend 1",
        "management": "observed",
        "fleet": "friends",
        "watch": "quiet",
        "discarded_extra_content": None,
    }
    assert "Added !deadbe0f to fleet friends." in result.stderr
    record = _records(env)["deadbe0f"]
    assert record.management is ManagementMode.OBSERVED
    assert (record.short_name, record.long_name) == ("EX1", "Example friend 1")
    assert (record.fleet, record.watch) == ("friends", "quiet")
    # Not the CLIENT/EU_868 defaults: nobody read them from this node.
    assert (record.role, record.region, record.hw_model) == ("", "", "")
    assert record.first_added_ts is not None
    assert not record.is_archived
    assert len(backups.list_backups(path)) == backups_before + 1


def test_add_needs_only_a_fleet(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[])

    result = invoke(runner, ["fleet", "add", "deadbe0f", "--fleet", "friends", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert result.stdout == ""
    record = _records(env)["deadbe0f"]
    assert (record.short_name, record.long_name, record.watch) == ("", "", "")


@pytest.mark.parametrize("archived_at", [None, _WHEN], ids=["active", "archived"])
def test_add_of_a_node_with_a_row_is_refused(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    archived_at: datetime | None,
) -> None:
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01", notes="mine", archived_at=archived_at)])
    before = db_fingerprint(path)

    result = invoke(runner, ["fleet", "add", "deadbe01", "--fleet", "friends", "--yes"], env)

    assert result.exit_code == ExitCode.DB
    assert "Node !deadbe01 already has a row in the database" in result.stderr
    if archived_at is None:
        assert "`mesh fleet set deadbe01 --fleet friends`" in result.stderr
    else:
        assert "archived via `mesh db forget`" in result.stderr
        assert "mesh fleet set" not in result.stderr
    assert db_fingerprint(path) == before


def test_add_refuses_a_node_with_a_row_before_it_asks(
    runner: CliRunner, env: dict[str, str], two_nodes: Path
) -> None:
    before = db_fingerprint(two_nodes)

    result = invoke(runner, ["fleet", "add", "deadbe01", "--fleet", "friends"], env)

    assert result.exit_code == ExitCode.DB  # not the unattended prompt's refusal
    assert "already has a row" in result.stderr
    assert db_fingerprint(two_nodes) == before


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["zzz", "--fleet", "friends"], "Cannot parse node id"),
        (["deadbe01"], "Missing option '--fleet'"),
        (["deadbe01", "--fleet", "hill tops"], "'hill tops' is not a fleet name"),
        (["deadbe01", "--fleet", ""], "a fleet name is needed"),
        (["deadbe01", "--fleet", "f", "--watch", "loud"], "'loud' is not one of"),
        (["deadbe01", "--fleet", "f", "--short-name", "ABCDE"], "5 bytes, over the limit of 4"),
        (["deadbe01", "--fleet", "f", "--short-name", "żół"], "6 bytes, over the limit of 4"),
        (["deadbe01", "--fleet", "f", "--long-name", "x" * 25], "25 bytes, over the limit of 24"),
        (["deadbe01", "--fleet", "f", "--long-name", "a\nb"], "control character"),
        (["ffffffff", "--fleet", "f"], "no node can have"),
        (["00000003", "--fleet", "f"], "no node can have"),
    ],
)
def test_add_checks_its_arguments_before_opening_the_database(
    runner: CliRunner, env: dict[str, str], tmp_path: Path, argv: list[str], message: str
) -> None:
    env["MESHPROVISION_DB_PATH"] = str(tmp_path / "no-such-db.ods")

    result = invoke(runner, ["fleet", "add", *argv, "--yes"], env)

    assert result.exit_code == 2
    assert message in result.stderr


@pytest.mark.parametrize("name", ["ABCD", "żó", "🦊"], ids=["ascii", "two-byte", "emoji"])
def test_a_short_name_of_exactly_four_bytes_is_accepted(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], name: str
) -> None:
    seed_db(nodes=[])

    result = invoke(
        runner, ["fleet", "add", "deadbe01", "--fleet", "f", "--short-name", name, "--yes"], env
    )

    assert result.exit_code == 0, result.stderr
    assert _records(env)["deadbe01"].short_name == name


def test_provision_leaves_an_added_node_alone_until_enrolled_and_keeps_its_fleet(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], bus: DeviceBus
) -> None:
    Path(env["MESHPROVISION_TEMPLATE_PATH"]).with_name("fleets.yaml").write_text(
        "fleets: {friends: , hilltops: }", encoding="utf-8"
    )
    seed_db(nodes=[])
    argv = ["fleet", "add", "deadbe01", "--fleet", "hilltops", "--watch", "critical", "--yes"]
    assert invoke(runner, argv, env).exit_code == 0
    iface = bus.use(FakeMeshInterface("deadbe01"))
    port = ["--port", "/dev/ttyFAKE0", "--yes"]

    refused = invoke(runner, ["provision", *port], env)

    assert refused.exit_code == ExitCode.PROVISIONING
    assert "--enroll" in refused.stderr
    assert iface.localNode.written_sections == []

    enrolled = invoke(runner, ["provision", *port, "--enroll"], env)

    assert enrolled.exit_code == 0, enrolled.stderr
    record = _records(env)["deadbe01"]
    assert record.management is ManagementMode.TEMPLATE
    assert (record.fleet, record.watch) == ("hilltops", "critical")


def test_adopt_of_an_added_node_keeps_its_fleet(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], bus: DeviceBus
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", fleet="friends", watch="quiet")])
    bus.use(FakeMeshInterface("deadbe01", short_name="AB01", long_name="Adopted 01"))

    result = invoke(runner, ["adopt", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    record = _records(env)["deadbe01"]
    assert (record.short_name, record.fleet, record.watch) == ("AB01", "friends", "quiet")


# --- set --------------------------------------------------------------------------


@pytest.fixture
def two_nodes(seed_db: Callable[..., Path]) -> Path:
    return seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                short_name="A1",
                notes="a note",
                management=ManagementMode.TEMPLATE,
                authorized_admin_keys=("ADMIN1_pub",),
                build_env="rak4631",
                first_added_ts=_WHEN,
                last_updated_ts=_WHEN,
            ),
            NodeRecord(
                node_id="deadbe02",
                short_name="A2",
                fleet="hilltops",
                watch="quiet",
                first_added_ts=_WHEN,
                last_updated_ts=_WHEN,
            ),
        ]
    )


@pytest.mark.usefixtures("two_nodes")
def test_set_changes_only_those_cells(runner: CliRunner, env: dict[str, str]) -> None:
    before = _records(env)

    result = invoke(
        runner,
        ["fleet", "set", "deadbe01", "!deadbe02", "--fleet", "hilltops", "--yes", "--json"],
        env,
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout) == {
        "nodes": [
            {"node_id": "deadbe01", "fleet": "hilltops", "watch": "", "changed": True},
            {"node_id": "deadbe02", "fleet": "hilltops", "watch": "quiet", "changed": False},
        ],
        "discarded_extra_content": None,
    }
    assert "Set fleet hilltops on !deadbe01." in result.stderr
    assert "Already so: !deadbe02." in result.stderr
    after = _records(env)
    # last_updated_ts included: mesh health ignores what was heard before it.
    assert after["deadbe01"] == before["deadbe01"].with_updates(fleet="hilltops")
    assert after["deadbe02"] == before["deadbe02"]


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        (["--no-fleet"], ("", "quiet")),
        (["--watch", "critical"], ("hilltops", "critical")),
        (["--fleet", "town", "--watch", "normal"], ("town", "normal")),
        (["--no-fleet", "--watch", "critical"], ("", "critical")),
    ],
)
@pytest.mark.usefixtures("two_nodes")
def test_set_options(
    runner: CliRunner, env: dict[str, str], options: list[str], expected: tuple[str, str]
) -> None:
    result = invoke(runner, ["fleet", "set", "deadbe02", *options, "--yes"], env)

    assert result.exit_code == 0, result.stderr
    record = _records(env)["deadbe02"]
    assert (record.fleet, record.watch) == expected


def test_set_leaves_empty_timestamps_empty(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """A row typed by hand has none; a new one would hide its drift just the same."""
    seed_db(nodes=[NodeRecord(node_id="deadbe01")])

    result = invoke(runner, ["fleet", "set", "deadbe01", "--fleet", "town", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    record = _records(env)["deadbe01"]
    assert (record.fleet, record.first_added_ts, record.last_updated_ts) == ("town", None, None)


def test_set_with_nothing_to_change_asks_and_writes_nothing(
    runner: CliRunner, env: dict[str, str], two_nodes: Path
) -> None:
    before = db_fingerprint(two_nodes)

    result = invoke(
        runner, ["fleet", "set", "deadbe02", "deadbe02", "--fleet", "hilltops", "--json"], env
    )

    assert result.exit_code == 0, result.stderr
    assert "nothing to do" in result.stderr
    assert json.loads(result.stdout)["nodes"] == [
        {"node_id": "deadbe02", "fleet": "hilltops", "watch": "quiet", "changed": False}
    ]
    assert db_fingerprint(two_nodes) == before


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (["deadbe01"], "Nothing to set"),
        (["--fleet", "f"], "Missing argument"),
        (["deadbe01", "--fleet", "f", "--no-fleet"], "not both"),
        (["deadbe01", "--watch", "quiet", "--no-watch"], "not both"),
        (["deadbe01", "--fleet", "-f"], "is not a fleet name"),
        (["deadbe01", "zzz", "--fleet", "f"], "Cannot parse node id"),
    ],
)
def test_set_checks_its_arguments_before_opening_the_database(
    runner: CliRunner, env: dict[str, str], tmp_path: Path, argv: list[str], message: str
) -> None:
    env["MESHPROVISION_DB_PATH"] = str(tmp_path / "no-such-db.ods")

    result = invoke(runner, ["fleet", "set", *argv, "--yes"], env)

    assert result.exit_code == 2
    assert message in result.stderr


def test_set_with_one_unknown_node_changes_none(
    runner: CliRunner, env: dict[str, str], two_nodes: Path
) -> None:
    before = db_fingerprint(two_nodes)

    result = invoke(
        runner, ["fleet", "set", "deadbe01", "cafe0001", "--fleet", "town", "--yes"], env
    )

    assert result.exit_code == ExitCode.DATASOURCE
    assert "!cafe0001 not found in database" in result.stderr
    assert "mesh fleet add" in result.stderr
    assert db_fingerprint(two_nodes) == before


def test_set_of_an_archived_node_is_refused(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(
        nodes=[NodeRecord(node_id="deadbe01"), NodeRecord(node_id="deadbe02", archived_at=_WHEN)]
    )
    before = db_fingerprint(path)

    result = invoke(
        runner, ["fleet", "set", "deadbe01", "deadbe02", "--fleet", "town", "--yes"], env
    )

    assert result.exit_code == ExitCode.PROVISIONING
    assert "Node !deadbe02 was archived via `mesh db forget`." in result.stderr
    assert db_fingerprint(path) == before


# --- every writer: confirmation, lock, extra content --------------------------------

_WRITERS = pytest.mark.parametrize(
    "argv",
    [
        ["fleet", "add", "deadbe0f", "--fleet", "town"],
        ["fleet", "set", "deadbe01", "--fleet", "town"],
    ],
    ids=["add", "set"],
)


@_WRITERS
def test_a_writer_needs_a_yes(
    runner: CliRunner, env: dict[str, str], two_nodes: Path, argv: list[str]
) -> None:
    before = db_fingerprint(two_nodes)

    unattended = invoke(runner, argv, env)
    declined = invoke(runner, ["--interactive", *argv], env, input="n\n")

    assert unattended.exit_code == ExitCode.PROVISIONING
    assert "--yes" in unattended.stderr
    assert declined.exit_code == ExitCode.INTERRUPTED
    assert db_fingerprint(two_nodes) == before

    accepted = invoke(runner, ["--interactive", *argv], env, input="y\n")

    assert accepted.exit_code == 0, accepted.stderr
    assert db_fingerprint(two_nodes) != before


@_WRITERS
def test_a_writer_takes_the_write_lock(
    runner: CliRunner, env: dict[str, str], two_nodes: Path, argv: list[str]
) -> None:
    env["MESHPROVISION_LOCK_TIMEOUT"] = "0.1"

    with locking.exclusive_lock(two_nodes):
        result = invoke(runner, [*argv, "--yes"], env)

    assert result.exit_code == ExitCode.DB
    assert "fleet add" in result.stderr  # the hint lists it among the lock's holders


@_WRITERS
def test_a_writer_refuses_extra_content_unless_told_to_discard_it(
    runner: CliRunner, env: dict[str, str], two_nodes: Path, argv: list[str]
) -> None:
    add_ods_sheet(two_nodes, "Inventory", [["antenna"]])
    before = two_nodes.read_bytes()

    refused = invoke(runner, [*argv, "--yes"], env)

    assert refused.exit_code == ExitCode.DB
    assert "Inventory.A1" in refused.stderr
    assert two_nodes.read_bytes() == before

    result = invoke(runner, [*argv, "--yes", "--json", "--discard-extra-content"], env)

    assert result.exit_code == 0, result.stderr
    discarded = json.loads(result.stdout)["discarded_extra_content"]
    assert discarded["places"] == ["Inventory.A1 (sheet 'Inventory', 1 cell(s))"]
    assert Path(discarded["backup"]).read_bytes() == before
    assert "Inventory" not in ods_read.read_raw(two_nodes).sheets


@pytest.mark.usefixtures("three_fleets")
def test_db_list_json_has_both_values(runner: CliRunner, env: dict[str, str]) -> None:
    result = invoke(runner, ["db", "list", "--json"], env)

    nodes = {node["node_id"]: node for node in json.loads(result.stdout)["nodes"]}
    assert (nodes["deadbe01"]["fleet"], nodes["deadbe01"]["watch"]) == ("hilltops", "critical")
    assert (nodes["deadbe06"]["fleet"], nodes["deadbe06"]["watch"]) == ("", "")

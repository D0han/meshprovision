"""Content a mesh save would delete: read commands warn, write commands refuse at open.

mesh rebuilds the database from its ``Nodes`` and ``Keys`` columns on
every save, so a sheet an operator added in LibreOffice, or a cell right
of a sheet's last column, would be gone after the next write.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from odf import opendocument
from odf import table as odf_table
from odf.text import P

from meshprovision.db import backups, ods
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.ods_cells import MAX_REPEAT
from tests.conftest import WIDE_TERMINAL_COLUMNS
from tests.e2e.conftest import FakeMeshInterface, invoke
from tests.unit.conftest import add_ods_sheet, append_ods_cells

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e


def _seed_with_inventory(seed_db: Callable[..., Path]) -> Path:
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    add_ods_sheet(path, "Inventory", [["item", "count"], ["antenna", "4"]])
    return path


def test_db_verify_reports_an_extra_sheet_as_an_error(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    _seed_with_inventory(seed_db)

    result = invoke(runner, ["db", "verify", "--json"], env)

    assert result.exit_code == 4
    [problem] = [p for p in json.loads(result.stdout)["problems"] if p["kind"] == "extra_content"]
    assert problem["severity"] == "error"
    assert problem["sheet"] == "Inventory"
    assert problem["ref"] == "Inventory.A1"


def test_read_commands_still_load_and_warn(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    append_ods_cells(path, "Nodes", 2, ["kept in van"])

    result = invoke(runner, ["db", "list", "--json"], env)

    assert result.exit_code == 0
    assert json.loads(result.stdout)["nodes"][0]["node_id"] == "deadbe01"
    assert "Nodes." in result.stderr
    assert "would delete it" in result.stderr


def test_db_forget_refuses_and_leaves_the_file_unchanged(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed_with_inventory(seed_db)
    before = path.read_bytes()

    result = invoke(runner, ["db", "forget", "deadbe01", "--yes"], env)

    assert result.exit_code == 4
    assert "Inventory.A1" in result.stderr
    assert "nothing was changed" in result.stderr
    assert "another file" in result.stderr
    assert path.read_bytes() == before


def test_provision_refuses_before_touching_the_device(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], bus: DeviceBus
) -> None:
    path = seed_db()
    add_ods_sheet(path, "Inventory", [["antenna"]])
    before = path.read_bytes()
    iface = bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 4
    assert "Inventory.A1" in result.stderr
    assert iface.localNode.written_sections == []
    assert path.read_bytes() == before


def test_provision_dry_run_still_plans_with_a_warning(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], bus: DeviceBus
) -> None:
    add_ods_sheet(seed_db(), "Inventory", [["antenna"]])
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--dry-run"], env)

    assert result.exit_code == 0
    assert "Inventory.A1" in result.stderr


def test_db_restore_proceeds_and_its_pre_restore_backup_keeps_the_content(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path
) -> None:
    """Restore replaces the file whole, after copying it byte for byte: nothing is lost."""
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    backup_dir = tmp_path / "backups"
    seed_db(nodes=[NodeRecord(node_id="deadbe02", short_name="OLD2", region="EU_868")])
    invoke(runner, ["db", "backup", "--backup-dir", str(backup_dir)], env)
    old_backup = next(backup_dir.glob("*.ods"))
    with_inventory = _seed_with_inventory(seed_db).read_bytes()

    result = invoke(
        runner, ["db", "restore", str(old_backup), "--yes", "--backup-dir", str(backup_dir)], env
    )

    assert result.exit_code == 0
    pre_restore = [
        info.path
        for info in backups.list_backups(db_path, backup_dir=backup_dir)
        if info.path != old_backup
    ]
    assert [p.read_bytes() for p in pre_restore] == [with_inventory]
    kinds = {w.kind for w in ods.parse_database(with_inventory, source=db_path).warnings}
    assert ods.IntegrityWarningKind.EXTRA_CONTENT in kinds


def test_init_over_an_existing_database_with_extra_content_writes_nothing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed_with_inventory(seed_db)
    before = path.read_bytes()

    invoke(runner, ["init", "--yes"], env)

    assert path.read_bytes() == before


def test_the_refusal_names_read_commands_with_this_db_path(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """rs72 F2: run as printed, each read command must check the same database."""
    path = _seed_with_inventory(seed_db)
    other = {key: value for key, value in env.items() if key != "MESHPROVISION_DB_PATH"}
    other["COLUMNS"] = WIDE_TERMINAL_COLUMNS

    result = invoke(runner, ["--db-path", str(path), "db", "forget", "deadbe01", "--yes"], other)

    assert result.exit_code == 4
    flat = " ".join(result.stderr.split())
    for command in ("status", "db list", "db verify"):
        assert f"`mesh --db-path {path} {command}`" in flat


def test_db_verify_names_the_cell_once(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """rs72 F4: not "Inventory.Inventory.A1: Inventory.A1: ..."."""
    _seed_with_inventory(seed_db)

    result = invoke(runner, ["db", "verify"], {**env, "COLUMNS": WIDE_TERMINAL_COLUMNS})

    assert result.exit_code == 4
    output = result.stdout + result.stderr
    assert "  Inventory.A1: content in sheet 'Inventory'" in output
    assert "Inventory.Inventory" not in output
    assert "A1: Inventory.A1" not in output


# ---------------------------------------------------------------------------
# fw28b B1: --discard-extra-content saves anyway, after a backup of the file as it was.
# ---------------------------------------------------------------------------


def _sheets(path: Path) -> set[str]:
    from meshprovision.db import ods_read

    return set(ods_read.read_raw(path).sheets)


def test_db_forget_with_discard_backs_up_then_saves_without_the_content(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """Before fw28b there was no way past the refusal but editing the file by hand."""
    path = _seed_with_inventory(seed_db)
    before = path.read_bytes()

    result = invoke(
        runner, ["db", "forget", "deadbe01", "--yes", "--discard-extra-content", "--json"], env
    )

    assert result.exit_code == 0, result.stderr
    discarded = json.loads(result.stdout)["discarded_extra_content"]
    assert discarded["places"] == ["Inventory.A1 (sheet 'Inventory', 4 cell(s))"]
    backup = Path(discarded["backup"])
    assert backup.read_bytes() == before
    assert "Inventory" not in _sheets(path)
    assert ods.load_database(path).nodes[0]["archived_at"]
    assert "--discard-extra-content" in result.stderr
    assert backup.name in "".join(result.stderr.split())


def test_discard_reports_null_when_there_is_nothing_to_discard(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    backups_before = backups.list_backups(path)

    result = invoke(
        runner, ["db", "forget", "deadbe01", "--yes", "--discard-extra-content", "--json"], env
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["discarded_extra_content"] is None
    # Only the save's own backup, no extra one.
    assert len(backups.list_backups(path)) == len(backups_before) + 1


def test_db_forget_json_reports_null_without_the_flag(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])

    result = invoke(runner, ["db", "forget", "deadbe01", "--yes", "--json"], env)

    assert json.loads(result.stdout)["discarded_extra_content"] is None


def test_provision_with_discard_writes_and_reports_it_in_the_plan_json(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], bus: DeviceBus
) -> None:
    path = seed_db()
    add_ods_sheet(path, "Inventory", [["antenna"]])
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(
        runner,
        ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--json", "--discard-extra-content"],
        env,
    )

    assert result.exit_code == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["discarded_extra_content"]["places"][0].startswith("Inventory.A1")
    assert "Inventory" not in _sheets(path)


@pytest.mark.parametrize(
    "argv",
    [
        ["admin", "import", "--help"],
        ["admin", "bootstrap", "--help"],
        ["adopt", "--help"],
        ["db", "renumber", "--help"],
        ["db", "forget", "--help"],
        ["provision", "--help"],
    ],
)
def test_every_write_command_takes_the_flag(
    runner: CliRunner, env: dict[str, str], argv: list[str]
) -> None:
    result = invoke(runner, argv, {**env, "COLUMNS": WIDE_TERMINAL_COLUMNS})

    assert "--discard-extra-content" in result.stdout


def test_device_id_and_notes_survive_a_discarding_save_and_only_the_extra_sheet_goes(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """fw28a+b: the device_id column is mesh's own, notes are the operator's; both stay."""
    path = seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                short_name="MT00",
                region="EU_868",
                device_id="0d" * 16,
                notes="mast on the barn",
            )
        ]
    )
    add_ods_sheet(path, "Inventory", [["item"], ["antenna"]])
    [extra] = [
        w
        for w in ods.load_database(path).warnings
        if w.kind == ods.IntegrityWarningKind.EXTRA_CONTENT
    ]
    assert extra.sheet == "Inventory"

    refused = invoke(runner, ["db", "forget", "deadbe01", "--yes"], env)
    assert refused.exit_code == 4

    result = invoke(
        runner, ["db", "forget", "deadbe01", "--yes", "--discard-extra-content", "--json"], env
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["discarded_extra_content"]["places"][0].startswith(
        "Inventory.A1"
    )
    loaded = ods.load_database(path)
    assert loaded.warnings == ()
    [row] = loaded.nodes
    assert row["device_id"] == "0d" * 16
    assert row["notes"] == "mast on the barn"
    assert row["archived_at"]
    assert "Inventory" not in _sheets(path)


def _add_huge_repeat_sheet(path: Path) -> None:
    """R81 S1: a sheet whose one row and cell claim 4000-digit repeat counts."""
    doc = opendocument.load(str(path))
    sheet = odf_table.Table(name="Scratch")
    row = odf_table.TableRow()
    row.setAttribute("numberrowsrepeated", "9" * 4000)
    cell = odf_table.TableCell(valuetype="string", stringvalue="x")
    cell.addElement(P(text="x"))
    cell.setAttribute("numbercolumnsrepeated", "9" * 4000)
    row.addElement(cell)
    sheet.addElement(row)
    doc.spreadsheet.addElement(sheet)
    with path.open("wb") as fh:
        doc.write(fh)


def test_a_hostile_repeat_count_warns_instead_of_crashing_every_command(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """R81 S1: db verify and db list used to die with a ValueError traceback."""
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    _add_huge_repeat_sheet(path)

    verify = invoke(runner, ["db", "verify", "--json"], env)
    listed = invoke(runner, ["db", "list", "--json"], env)

    assert verify.exit_code == 4
    [problem] = [p for p in json.loads(verify.stdout)["problems"] if p["kind"] == "extra_content"]
    assert problem["ref"] == "Scratch.A1"
    assert f"{MAX_REPEAT**2} cell(s)" in problem["message"]
    assert listed.exit_code == 0
    assert json.loads(listed.stdout)["nodes"][0]["node_id"] == "deadbe01"
    assert "Scratch.A1" in listed.stderr
    for result in (verify, listed):
        assert "Traceback" not in result.stdout + result.stderr


def _add_four_million_rows(path: Path) -> None:
    """R82 S1: 4000 Nodes rows each repeated 1024 times (a ~400 KB file)."""
    doc = opendocument.load(str(path))
    nodes = next(
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    )
    for _ in range(4000):
        row = odf_table.TableRow(numberrowsrepeated=1024)
        cell = odf_table.TableCell(valuetype="string", stringvalue="deadbe02")
        cell.addElement(P(text="deadbe02"))
        row.addElement(cell)
        nodes.addElement(row)
    with path.open("wb") as fh:
        doc.write(fh)


def test_millions_of_repeated_rows_are_refused_cleanly_by_every_command(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """R82 S1: db verify ran two minutes, used 2.4 GB, then died with MemoryError."""
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    _add_four_million_rows(path)
    before = path.read_bytes()

    results = [
        invoke(runner, ["db", "verify"], env),
        invoke(runner, ["db", "list"], env),
        invoke(runner, ["db", "forget", "deadbe01", "--yes"], env),
    ]

    for result in results:
        assert result.exit_code == 4, result.stderr
        assert "more than 100000 data rows" in result.stderr
        assert "Traceback" not in result.stdout + result.stderr
    assert path.read_bytes() == before

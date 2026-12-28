"""``Nodes.fleet`` and ``Nodes.watch``: old files, later files, typed values."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from odf import opendocument
from odf import table as odf_table
from odf.text import P

from meshprovision.db import ods, ods_read, ods_write, schema
from meshprovision.db.keys import KeyRepository
from meshprovision.db.nodes import NodeRecord, NodeRepository
from meshprovision.db.renumber import renumber_rows
from meshprovision.db.verify import DbProblemKind, ProblemSeverity, verify_database
from meshprovision.errors import DbIntegrityError
from meshprovision.fleet import Watch
from meshprovision.nodeid import NodeId
from tests.unit.conftest import edit_ods_cell, libreoffice_round_trip

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.unit

_COLUMNS = ("fleet", "watch")


def _write(path: Path, *records: NodeRecord) -> Path:
    ods_write.write_database(
        path, nodes=[record.to_row() for record in records], keys=[], backup=False
    )
    return path


def _load(path: Path) -> ods.OdsDatabase:
    db = ods.OdsDatabase(path)
    db.load()
    return db


def _drop_columns_from(path: Path, first: str, *, own: tuple[str, str] | None = None) -> None:
    """Remove ``first`` and every later ``Nodes`` column: a file from before it.

    ``own`` is the title and the first row's value of a column the operator
    then added in ``first``'s place.
    """
    spec = schema.NODES_SHEET_SPEC
    count = len(spec.columns) - spec.column_index(first)
    doc = opendocument.load(str(path))
    [table] = [
        t
        for t in doc.spreadsheet.getElementsByType(odf_table.Table)
        if t.getAttribute("name") == "Nodes"
    ]
    for row in table.getElementsByType(odf_table.TableRow):
        for cell in row.getElementsByType(odf_table.TableCell)[-count:]:
            row.removeChild(cell)
    for row, text in zip(table.getElementsByType(odf_table.TableRow), own or (), strict=False):
        if text:
            cell = odf_table.TableCell(valuetype="string", stringvalue=text)
            cell.addElement(P(text=text))
            row.addElement(cell)
    with path.open("wb") as fh:
        doc.write(fh)


def test_the_columns_follow_lora_ota_in_their_shipped_order() -> None:
    """The order can never change: a header is matched by position."""
    names = schema.NODES_SHEET_SPEC.column_names()

    assert names[names.index("lora_ota") + 1 :][:2] == _COLUMNS
    for name in _COLUMNS:
        spec = schema.NODES_SHEET_SPEC.column(name)
        assert spec.legacy_optional and spec.appended_after_extra_content
        assert spec.kind is schema.ColumnKind.TEXT
        assert not spec.secret and not spec.required


def test_watch_has_a_dropdown_with_every_value(tmp_path: Path) -> None:
    spec = schema.NODES_SHEET_SPEC.column("watch")
    assert spec.allowed == tuple(Watch)
    assert spec.validation_name == "mp_watch"

    path = _write(tmp_path / "db.ods", NodeRecord(node_id="deadbe01"))

    doc = opendocument.load(str(path))
    [validation] = [
        v
        for v in doc.spreadsheet.getElementsByType(odf_table.ContentValidation)
        if v.getAttribute("name") == "mp_watch"
    ]
    assert '"critical";"normal";"quiet"' in validation.getAttribute("condition")


@pytest.mark.parametrize("first", ["build_env", "fleet", "watch"])
def test_a_sheet_from_before_a_column_loads_and_gains_it(tmp_path: Path, first: str) -> None:
    path = _write(tmp_path / "db.ods", NodeRecord(node_id="deadbe01", notes="kept"))
    _drop_columns_from(path, first)
    db = _load(path)
    assert db.warnings == ()
    (row,) = db.rows("Nodes")
    assert (row["fleet"], row["watch"]) == ("", "")

    db.replace(
        "Nodes",
        [NodeRecord.from_row(row).with_updates(fleet="hilltops", watch="critical").to_row()],
    )
    db.save()

    header = ods_read.read_raw(path).sheets["Nodes"].header
    assert tuple(header) == schema.NODES_SHEET_SPEC.column_names()
    reread = _load(path)
    assert reread.warnings == ()
    record = NodeRecord.from_row(reread.rows("Nodes")[0])
    assert (record.fleet, record.watch, record.notes) == ("hilltops", "critical", "kept")
    assert record.watch_level is Watch.CRITICAL


@pytest.mark.parametrize(("title", "row_number"), [("", 2), ("shelf", 1)])
def test_an_operator_column_in_fleet_s_slot_stays_extra_content(
    tmp_path: Path, title: str, row_number: int
) -> None:
    path = _write(tmp_path / "db.ods", NodeRecord(node_id="deadbe01"))
    _drop_columns_from(path, "fleet", own=(title, "hilltops"))

    db = _load(path)

    assert db.rows("Nodes")[0]["fleet"] == ""
    letter = schema.NODES_SHEET_SPEC.letter("fleet")
    assert [(w.kind, w.cell) for w in db.warnings] == [
        (ods.IntegrityWarningKind.EXTRA_CONTENT, f"Nodes.{letter}{row_number}")
    ]
    with pytest.raises(DbIntegrityError):
        db.refuse_if_save_would_delete_content()


@pytest.mark.parametrize(
    ("column", "typed"), [("watch", "paged"), ("fleet", "Hill Tops"), ("fleet", "a/b")]
)
def test_an_unrecognized_value_loads_with_a_warning_and_survives_a_save(
    tmp_path: Path, column: str, typed: str
) -> None:
    """A value a later mesh adds, or a typo, must neither refuse the load nor be lost."""
    path = _write(tmp_path / "db.ods", NodeRecord(node_id="deadbe01"))
    edit_ods_cell(path, "Nodes", column, 2, typed)

    db = _load(path)

    letter = schema.NODES_SHEET_SPEC.letter(column)
    [warning] = db.warnings
    assert warning.kind is ods.IntegrityWarningKind.UNRECOGNIZED_VALUE
    assert (warning.cell, warning.column, warning.cached) == (f"Nodes.{letter}2", column, typed)
    message = warning.message()
    assert message.startswith(f"Nodes.{letter}2: {column} value {typed!r} is not ")
    assert "kept as it is" in message
    db.refuse_if_save_would_delete_content()  # not extra content: writes stay allowed

    nodes = NodeRepository(db)
    nodes.upsert(nodes.get("deadbe01").with_updates(notes="changed"))
    db.save()

    assert _load(path).rows("Nodes")[0][column] == typed


def test_a_value_typed_with_a_capital_is_the_same_value(tmp_path: Path) -> None:
    """LibreOffice may capitalize the first letter of a typed word."""
    path = _write(tmp_path / "db.ods", NodeRecord(node_id="deadbe01"))
    edit_ods_cell(path, "Nodes", "watch", 2, "Critical")
    edit_ods_cell(path, "Nodes", "fleet", 2, "Hilltops")

    db = _load(path)

    assert db.warnings == ()
    record = NodeRecord.from_row(db.rows("Nodes")[0])
    assert (record.fleet, record.watch) == ("hilltops", "critical")


def test_verify_reports_an_unrecognized_value_as_a_warning(tmp_path: Path) -> None:
    path = _write(tmp_path / "db.ods", NodeRecord(node_id="deadbe01"))
    edit_ods_cell(path, "Nodes", "watch", 2, "paged")
    db = _load(path)

    report = verify_database(
        path=path,
        warnings=db.warnings,
        nodes=NodeRepository(db),
        keys=KeyRepository(db),
        template=None,
        known_bad=frozenset(),
    )

    [problem] = [p for p in report.problems if p.kind is DbProblemKind.UNRECOGNIZED_VALUE]
    assert problem.kind.value == "unrecognized_value"
    assert problem.severity is ProblemSeverity.WARNING
    assert "'paged'" in problem.message


def test_a_renumbered_row_keeps_its_fleet_and_watch(db: ods.OdsDatabase) -> None:
    nodes, keys = NodeRepository(db), KeyRepository(db)
    record = nodes.upsert(NodeRecord(node_id="deadbe01", fleet="hilltops", watch="quiet"))
    old, new = record.node, NodeId.from_hex("cafe0002")
    assert record.last_updated_ts is not None

    renumber_rows(nodes, keys, old=old, new=new, now=record.last_updated_ts)

    moved = nodes.get(new)
    assert (moved.fleet, moved.watch) == ("hilltops", "quiet")


def test_the_columns_survive_a_libreoffice_save(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "db.ods", NodeRecord(node_id="deadbe01", fleet="hilltops", watch="critical")
    )
    libreoffice_round_trip(path)

    db = _load(path)

    assert db.warnings == ()
    record = NodeRecord.from_row(db.rows("Nodes")[0])
    assert (record.fleet, record.watch) == ("hilltops", "critical")

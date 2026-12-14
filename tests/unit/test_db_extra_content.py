"""Content a save would delete, beyond plain text right of the last column.

Each case is content mesh's rebuild drops: a titled column of the
operator's own (F1), a note far below the data (E2), a drawing, an image
or a merge's hidden cell (L1). A read loads it and warns; a write refuses.
The scanner's column and row arithmetic is pinned here too (T1, T3, T5).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from odf import draw as odf_draw
from odf import office as odf_office
from odf import opendocument
from odf import table as odf_table
from odf.text import H, P

from meshprovision.db import content_scan, ods, ods_cells, ods_read, schema
from meshprovision.errors import DbIntegrityError, SchemaError
from tests.unit.conftest import add_ods_sheet, libreoffice_round_trip

pytestmark = pytest.mark.unit

_EXAMPLE = Path(__file__).resolve().parents[2] / "data" / "nodes_db.example.ods"
_NODES_WIDTH = len(schema.NODES_SHEET_SPEC.columns)


def _example(tmp_path: Path) -> Path:
    # Loaded from a copy: a load refreshes a known-good copy next to the file.
    path = tmp_path / "example.ods"
    path.write_bytes(_EXAMPLE.read_bytes())
    return path


def _edit_table(path: Path, sheet: str, edit: Callable[[Any], None]) -> None:
    doc = opendocument.load(str(path))
    tables = doc.spreadsheet.getElementsByType(odf_table.Table)
    edit(next(t for t in tables if t.getAttribute("name") == sheet))
    with path.open("wb") as fh:
        doc.write(fh)


def _text_cell(text: str, **attrs: Any) -> Any:
    cell = odf_table.TableCell(valuetype="string", stringvalue=text, **attrs)
    cell.addElement(P(text=text))
    return cell


def _rows(table: Any) -> list[Any]:
    return list(table.getElementsByType(odf_table.TableRow))


def _pad_to_width(row: Any) -> None:
    cells = len(row.getElementsByType(odf_table.TableCell))
    if cells < _NODES_WIDTH:
        row.addElement(odf_table.TableCell(numbercolumnsrepeated=_NODES_WIDTH - cells))


def _extra(path: Path) -> list[ods.IntegrityWarning]:
    loaded = ods.load_database(path)
    return [w for w in loaded.warnings if w.kind == ods.IntegrityWarningKind.EXTRA_CONTENT]


def _refused(path: Path) -> DbIntegrityError:
    db = ods.OdsDatabase(path)
    db.load()
    with pytest.raises(DbIntegrityError) as excinfo:
        db.refuse_if_save_would_delete_content()
    return excinfo.value


# ---------------------------------------------------------------------------
# F1: a titled column right of the last one is extra content, not a bad header.
# ---------------------------------------------------------------------------


def test_a_titled_column_right_of_the_last_one_loads_and_is_extra_content(
    tmp_path: Path,
) -> None:
    path = _example(tmp_path)

    def _spare_column(table: Any) -> None:
        header, first = _rows(table)[:2]
        header.addElement(_text_cell("spare"))
        _pad_to_width(first)
        first.addElement(_text_cell("drawer 2"))

    _edit_table(path, "Nodes", _spare_column)

    [warning] = _extra(path)
    letter = schema.column_letter(_NODES_WIDTH)
    assert warning.cell == f"Nodes.{letter}1"
    assert "the Nodes sheet right of its last column, 2 cell(s)" in warning.message()
    assert f"Nodes.{letter}1" in _refused(path).message


def test_a_title_after_blank_header_cells_is_extra_content_too(tmp_path: Path) -> None:
    path = _example(tmp_path)

    def _spare_column(table: Any) -> None:
        header = _rows(table)[0]
        header.addElement(odf_table.TableCell(numbercolumnsrepeated=2))
        header.addElement(_text_cell("spare"))

    _edit_table(path, "Nodes", _spare_column)

    [warning] = _extra(path)
    assert warning.cell == f"Nodes.{schema.column_letter(_NODES_WIDTH + 2)}1"


def test_a_column_inserted_inside_the_header_is_still_a_schema_error(tmp_path: Path) -> None:
    path = _example(tmp_path)

    def _insert_column(table: Any) -> None:
        header = _rows(table)[0]
        header.insertBefore(_text_cell("spare"), header.childNodes[1])

    _edit_table(path, "Nodes", _insert_column)

    with pytest.raises(SchemaError) as excinfo:
        ods.load_database(path)
    assert excinfo.value.hint is not None
    assert "looks inserted at B1" in excinfo.value.hint
    assert "notes column" in excinfo.value.hint


def test_a_renamed_last_column_with_a_title_after_it_is_still_a_schema_error(
    tmp_path: Path,
) -> None:
    """A short legacy header plus a title puts that title where a schema column belongs."""
    path = _example(tmp_path)
    keys_width = len(schema.KEYS_SHEET_SPEC.columns)

    def _rename_last(table: Any) -> None:
        header = _rows(table)[0]
        cells = header.getElementsByType(odf_table.TableCell)
        header.insertBefore(_text_cell("spare"), cells[keys_width - 1])
        header.removeChild(cells[keys_width - 1])

    _edit_table(path, "Keys", _rename_last)

    with pytest.raises(SchemaError, match="header row"):
        ods.load_database(path)


# ---------------------------------------------------------------------------
# E2: in Nodes/Keys, the blank-row gap rule looks only at schema columns.
# ---------------------------------------------------------------------------


def _gap_then(row_cells: list[Any], *, gap_rows: int = 80) -> Callable[[Any], None]:
    def _edit(table: Any) -> None:
        gap = odf_table.TableRow(numberrowsrepeated=gap_rows)
        gap.addElement(odf_table.TableCell(numbercolumnsrepeated=1024))
        table.addElement(gap)
        last = odf_table.TableRow()
        for cell in row_cells:
            last.addElement(cell)
        table.addElement(last)

    return _edit


def test_a_note_right_of_the_columns_far_below_the_data_loads_and_is_extra_content(
    tmp_path: Path,
) -> None:
    path = _example(tmp_path)
    data_rows = len(ods.load_database(path).nodes)
    blank = odf_table.TableCell(numbercolumnsrepeated=_NODES_WIDTH)
    _edit_table(path, "Nodes", _gap_then([blank, _text_cell("van 3")]))

    [warning] = _extra(path)

    note_row = 1 + data_rows + 80 + 1
    assert warning.cell == f"Nodes.{schema.column_letter(_NODES_WIDTH)}{note_row}"
    assert "Nodes." in _refused(path).message


def test_a_note_right_of_the_columns_below_a_giant_filler_row_is_extra_content(
    tmp_path: Path,
) -> None:
    """r79 tests: past MAX_ROW_REPEAT the gap check must also look only at schema columns."""
    path = _example(tmp_path)
    data_rows = len(ods.load_database(path).nodes)
    blank = odf_table.TableCell(numbercolumnsrepeated=_NODES_WIDTH)
    gap_rows = ods_read.MAX_ROW_REPEAT + 1
    _edit_table(path, "Nodes", _gap_then([blank, _text_cell("van 3")], gap_rows=gap_rows))

    [warning] = _extra(path)

    note_row = 1 + data_rows + gap_rows + 1
    assert warning.cell == f"Nodes.{schema.column_letter(_NODES_WIDTH)}{note_row}"


def test_a_real_row_below_a_long_gap_is_still_refused(tmp_path: Path) -> None:
    path = _example(tmp_path)
    _edit_table(path, "Nodes", _gap_then([_text_cell("deadbe02")]))

    with pytest.raises(DbIntegrityError, match="consecutive blank rows"):
        ods.load_database(path)


# ---------------------------------------------------------------------------
# L1: drawings, images, text boxes and a merge's hidden cells are content.
# ---------------------------------------------------------------------------


def _rect(text: str) -> Any:
    shape = odf_draw.Rect(width="2cm", height="1cm", x="3cm", y="3cm")
    shape.addElement(P(text=text))
    return shape


def _text_box_frame(text: str) -> Any:
    frame = odf_draw.Frame(width="2cm", height="1cm", x="0cm", y="0cm")
    box = odf_draw.TextBox()
    box.addElement(P(text=text))
    frame.addElement(box)
    return frame


def test_a_drawing_on_the_sheet_itself_is_extra_content(tmp_path: Path) -> None:
    path = _example(tmp_path)

    def _add_shapes(table: Any) -> None:
        shapes = odf_table.Shapes()
        shapes.addElement(_rect("page note"))
        table.insertBefore(shapes, table.getElementsByType(odf_table.TableColumn)[0])

    _edit_table(path, "Nodes", _add_shapes)

    [warning] = _extra(path)
    assert warning.cell == "Nodes"
    assert "the Nodes sheet, 1 drawing object(s)" in warning.message()
    assert "Nodes (the Nodes sheet, 1 drawing object(s))" in _refused(path).message


def test_a_text_box_anchored_right_of_the_columns_is_extra_content(tmp_path: Path) -> None:
    path = _example(tmp_path)

    def _anchor_frame(table: Any) -> None:
        row = _rows(table)[1]
        _pad_to_width(row)
        cell = odf_table.TableCell()
        cell.addElement(_text_box_frame("boxed"))
        row.addElement(cell)

    _edit_table(path, "Nodes", _anchor_frame)

    [warning] = _extra(path)
    assert warning.cell == f"Nodes.{schema.column_letter(_NODES_WIDTH)}2"
    assert "1 cell(s)" in warning.message()


def test_an_image_anchored_to_a_kept_cell_is_extra_content(tmp_path: Path) -> None:
    path = _example(tmp_path)

    def _anchor_frame(table: Any) -> None:
        cell = _rows(table)[1].getElementsByType(odf_table.TableCell)[2]
        cell.addElement(_text_box_frame("photo"))

    _edit_table(path, "Nodes", _anchor_frame)

    [warning] = _extra(path)
    assert warning.cell == "Nodes"
    assert "1 drawing object(s)" in warning.message()


def test_a_merge_s_hidden_cell_right_of_the_columns_is_extra_content(tmp_path: Path) -> None:
    path = _example(tmp_path)

    def _merge(table: Any) -> None:
        row = _rows(table)[1]
        _pad_to_width(row)
        row.addElement(odf_table.TableCell(numbercolumnsspanned=2))
        hidden = odf_table.CoveredTableCell(valuetype="string")
        hidden.addElement(P(text="hidden"))
        row.addElement(hidden)

    _edit_table(path, "Nodes", _merge)

    [warning] = _extra(path)
    assert warning.cell == f"Nodes.{schema.column_letter(_NODES_WIDTH + 1)}2"


def test_formatted_or_validated_empty_cells_and_an_empty_merge_are_not_content(
    tmp_path: Path,
) -> None:
    path = _example(tmp_path)

    def _decorate(table: Any) -> None:
        row = _rows(table)[1]
        _pad_to_width(row)
        row.addElement(odf_table.TableCell(stylename="Default", numbercolumnsrepeated=3))
        row.addElement(odf_table.TableCell(contentvalidationname="val1"))
        row.addElement(odf_table.CoveredTableCell(numbercolumnsrepeated=2))

    _edit_table(path, "Nodes", _decorate)

    assert _extra(path) == []


# ---------------------------------------------------------------------------
# fw28b B1: only Nodes.notes is the operator's; a comment or a merged-away value is not kept.
# ---------------------------------------------------------------------------


def _comment(text: str) -> Any:
    note = odf_office.Annotation(display="true")
    note.addElement(P(text=text))
    return note


def test_a_comment_right_of_the_columns_is_extra_content(tmp_path: Path) -> None:
    """Before fw28b a comment was not content, and a save deleted it without a word."""
    path = _example(tmp_path)

    def _decorate(table: Any) -> None:
        row = _rows(table)[1]
        _pad_to_width(row)
        commented = odf_table.TableCell()
        commented.addElement(_comment("ask Ola"))
        row.addElement(commented)

    _edit_table(path, "Nodes", _decorate)

    [warning] = _extra(path)
    assert warning.cell == f"Nodes.{schema.column_letter(_NODES_WIDTH)}2"
    assert "the Nodes sheet, 1 comment(s)" in warning.message()
    assert "1 comment(s)" in _refused(path).message


def test_a_comment_on_a_kept_data_cell_is_extra_content(tmp_path: Path) -> None:
    path = _example(tmp_path)
    notes = schema.NODES_SHEET_SPEC.column_index("notes")

    def _decorate(table: Any) -> None:
        cell = _rows(table)[1].getElementsByType(odf_table.TableCell)[notes]
        cell.insertBefore(_comment("ask Ola"), cell.firstChild)

    _edit_table(path, "Nodes", _decorate)

    [warning] = _extra(path)
    assert warning.cell == f"Nodes.{schema.column_letter(notes)}2"
    assert "1 comment(s)" in warning.message()


def test_mesh_s_own_header_comments_are_not_content_even_after_libreoffice(
    tmp_path: Path,
) -> None:
    """Every header cell carries its column description as a comment; mesh rewrites them."""
    path = _example(tmp_path)
    libreoffice_round_trip(path)

    assert _extra(path) == []


def test_a_comment_on_an_extra_sheet_alone_is_extra_content(tmp_path: Path) -> None:
    path = _example(tmp_path)
    doc = opendocument.load(str(path))
    sheet = odf_table.Table(name="Scratch")
    row = odf_table.TableRow()
    commented = odf_table.TableCell()
    commented.addElement(_comment("todo"))
    row.addElement(commented)
    sheet.addElement(row)
    doc.spreadsheet.addElement(sheet)
    with path.open("wb") as fh:
        doc.write(fh)

    [warning] = _extra(path)
    assert warning.cell == "Scratch.A1"
    assert "sheet 'Scratch', 1 comment(s)" in warning.message()


@pytest.mark.parametrize(
    ("name", "shown"),
    [
        ("S" * 64, "S" * 64),
        ("S" * 65, "S" * 63 + "\u2026"),
        ("Long" * 5000, ("Long" * 16)[:63] + "\u2026"),
    ],
)
def test_a_long_extra_sheet_name_is_cut_in_every_message(
    tmp_path: Path, name: str, shown: str
) -> None:
    """R82 S2: a sheet name of any length used to be printed whole."""
    path = _example(tmp_path)
    add_ods_sheet(path, name, [["x"]])

    [warning] = _extra(path)
    assert warning.sheet == shown
    assert warning.cell == f"{shown}.A1"
    assert f"sheet {shown!r}, 1 cell(s)" in warning.message()
    refusal = _refused(path).message
    assert f"{shown}.A1" in refusal
    assert name not in refusal or len(name) <= ods.SHOWN_SHEET_NAME_MAX_CHARS


def test_a_value_a_merge_hid_inside_the_columns_is_extra_content(tmp_path: Path) -> None:
    """Before fw28b mesh read the merged cell and dropped what it hid, without a warning."""
    path = _example(tmp_path)

    def _merge(table: Any) -> None:
        row = _rows(table)[1]
        cells = row.getElementsByType(odf_table.TableCell)
        cells[1].setAttribute("numbercolumnsspanned", "2")
        hidden = odf_table.CoveredTableCell(valuetype="string")
        hidden.addElement(P(text="hidden"))
        row.insertBefore(hidden, cells[2])
        row.removeChild(cells[2])

    _edit_table(path, "Nodes", _merge)

    [warning] = _extra(path)
    assert warning.cell == "Nodes.C2"
    assert "the Nodes sheet, 1 value(s) hidden by a merge" in warning.message()


def test_an_empty_cell_a_merge_covers_inside_the_columns_is_not_content(tmp_path: Path) -> None:
    path = _example(tmp_path)

    def _merge(table: Any) -> None:
        row = _rows(table)[1]
        cells = row.getElementsByType(odf_table.TableCell)
        notes = schema.NODES_SHEET_SPEC.column_index("notes")
        cells[notes - 1].setAttribute("numbercolumnsspanned", "2")
        row.insertBefore(odf_table.CoveredTableCell(), cells[notes])
        row.removeChild(cells[notes])

    _edit_table(path, "Nodes", _merge)

    assert _extra(path) == []


# ---------------------------------------------------------------------------
# _scan_content arithmetic (T1, T3, T5).
# ---------------------------------------------------------------------------


def test_scan_counts_comments_but_not_on_the_header_row_left_of_the_first_column() -> None:
    def _commented(**attrs: Any) -> Any:
        cell = odf_table.TableCell(**attrs)
        cell.addElement(_comment("c"))
        return cell

    table = _table(
        _row(_commented(numbercolumnsrepeated=3), _commented()),
        _row(_commented(), numberrowsrepeated=2),
    )

    assert content_scan.scan_content(table, 3) == content_scan.ContentScan(
        column=3, row=1, count=0, comments=3
    )


def _table(*rows: Any) -> Any:
    table = odf_table.Table(name="Scan")
    for row in rows:
        table.addElement(row)
    return table


def _row(*cells: Any, **attrs: Any) -> Any:
    row = odf_table.TableRow(**attrs)
    for cell in cells:
        row.addElement(cell)
    return row


def test_scan_counts_only_the_part_of_a_repeat_at_or_right_of_the_first_column() -> None:
    """T1: a repeated cell straddling the boundary counts from the boundary on."""
    table = _table(
        _row(
            odf_table.TableCell(numbercolumnsrepeated=2),
            _text_cell("x", numbercolumnsrepeated=2),
        )
    )

    assert ods_read._scan_content(table, 3) == ods_read.ContentScan(column=3, row=1, count=1)


def test_scan_counts_covered_cells_as_columns() -> None:
    """T3a: two covered cells push "x" to column 3."""
    table = _table(
        _row(
            _text_cell("title", numbercolumnsspanned=3),
            odf_table.CoveredTableCell(numbercolumnsrepeated=2),
            _text_cell("x"),
        )
    )

    assert ods_read._scan_content(table, 3) == ods_read.ContentScan(column=3, row=1, count=1)


def test_scan_counts_a_formula_with_no_cached_text() -> None:
    """T3b: a formula cell is content even when its cached result is empty."""
    table = _table(_row(odf_table.TableCell(numbercolumnsrepeated=3), _formula_cell()))

    assert ods_read._scan_content(table, 3) == ods_read.ContentScan(column=3, row=1, count=1)


def _formula_cell() -> Any:
    return odf_table.TableCell(formula='of:=""')


def test_scan_numbers_rows_past_a_repeated_blank_run_and_counts_repeated_rows() -> None:
    """T5: the row number adds the repeat count; a repeated content row counts each row."""
    table = _table(
        _row(odf_table.TableCell()),
        _row(odf_table.TableCell(numbercolumnsrepeated=5), numberrowsrepeated=40),
        _row(odf_table.TableCell(numbercolumnsrepeated=3), _text_cell("x"), numberrowsrepeated=2),
    )

    assert ods_read._scan_content(table, 3) == ods_read.ContentScan(column=3, row=42, count=2)


def _note_rows(count: int) -> list[Any]:
    rows = []
    for index in range(count):
        row = odf_table.TableRow()
        row.addElement(odf_table.TableCell(numbercolumnsrepeated=_NODES_WIDTH))
        row.addElement(_text_cell(f"note {index}"))
        rows.append(row)
    return rows


def _real_row(node_id: str) -> Any:
    row = odf_table.TableRow()
    row.addElement(_text_cell(node_id))
    return row


def test_many_note_only_rows_above_a_real_row_load_and_warn(tmp_path: Path) -> None:
    """r72 check: 70 rows of notes right of the schema are not a blank-row gap."""
    path = _example(tmp_path)
    before = len(ods.load_database(path).nodes)

    def _notes_then_node(table: Any) -> None:
        for row in [*_note_rows(70), _real_row("deadbe7f")]:
            table.addElement(row)

    _edit_table(path, "Nodes", _notes_then_node)

    loaded = ods.load_database(path)
    assert len(loaded.nodes) == before + 1
    assert "deadbe7f" in {row["node_id"] for row in loaded.nodes}
    [warning] = [w for w in loaded.warnings if w.kind == ods.IntegrityWarningKind.EXTRA_CONTENT]
    assert "70 cell(s)" in warning.message()
    assert "Nodes." in _refused(path).message


def test_a_hundred_truly_blank_rows_above_a_real_row_are_still_refused(tmp_path: Path) -> None:
    path = _example(tmp_path)

    def _blank_then_node(table: Any) -> None:
        for _ in range(100):
            blank = odf_table.TableRow()
            blank.addElement(odf_table.TableCell(numbercolumnsrepeated=_NODES_WIDTH))
            table.addElement(blank)
        table.addElement(_real_row("deadbe7f"))

    _edit_table(path, "Nodes", _blank_then_node)

    with pytest.raises(DbIntegrityError, match="consecutive blank rows"):
        ods.load_database(path)


# ---------------------------------------------------------------------------
# R81 S1: a hostile repeat count is clamped, never a crash.
# ---------------------------------------------------------------------------

_HUGE = "9" * 4000


def _huge_repeat_sheet(path: Path) -> None:
    """Add a sheet holding one cell repeated 4000-digit times in 4000-digit rows."""
    doc = opendocument.load(str(path))
    sheet = odf_table.Table(name="Scratch")
    row = odf_table.TableRow()
    row.setAttribute("numberrowsrepeated", _HUGE)
    cell = _text_cell("x")
    cell.setAttribute("numbercolumnsrepeated", _HUGE)
    row.addElement(cell)
    sheet.addElement(row)
    doc.spreadsheet.addElement(sheet)
    with path.open("wb") as fh:
        doc.write(fh)


def test_a_four_thousand_digit_repeat_is_clamped_and_still_warns(tmp_path: Path) -> None:
    """Unclamped, 'N cell(s)' had over 4300 digits and str() raised ValueError."""
    path = _example(tmp_path)
    _huge_repeat_sheet(path)

    [warning] = _extra(path)
    assert warning.cell == "Scratch.A1"
    assert f"sheet 'Scratch', {ods_cells.MAX_REPEAT**2} cell(s)" in warning.message()
    assert "Scratch.A1" in _refused(path).message


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("3", 3),
        ("00000000003", 3),
        (str(ods_cells.MAX_REPEAT), ods_cells.MAX_REPEAT),
        (str(ods_cells.MAX_REPEAT + 1), ods_cells.MAX_REPEAT),
        ("9" * 4000, ods_cells.MAX_REPEAT),
        ("9" * 5000, ods_cells.MAX_REPEAT),
        ("abc", 7),
        ("", 7),
        # R82 T14: the exact bound, an 8-digit count under it, padding, other scripts.
        ("16777216", 16_777_216),
        ("16777217", 16_777_216),
        ("10000000", 10_000_000),
        (" 12 ", 12),
        (" " + "0" * 5000 + "3 ", 3),
        ("\u0663", 3),
        ("\u0661\u0662", 12),
        ("\u0669" * 5000, ods_cells.MAX_REPEAT),
        ("\u0660" * 5000 + "\u0665", 5),
    ],
)
def test_int_attr_clamps_huge_counts_and_falls_back_on_garbage(raw: str, expected: int) -> None:
    """5000 digits used to fall back to the default (int() refuses), not clamp."""
    cell = odf_table.TableCell()
    cell.setAttribute("numbercolumnsrepeated", raw)

    assert ods_cells.int_attr(cell, "numbercolumnsrepeated", default=7) == expected


def test_max_repeat_is_two_to_the_twenty_fourth() -> None:
    assert ods_cells.MAX_REPEAT == 16_777_216


def _repeated_rows(table: Any, *, elements: int, repeat: int) -> None:
    for _ in range(elements):
        row = odf_table.TableRow(numberrowsrepeated=repeat)
        row.addElement(_text_cell("deadbe7f"))
        table.addElement(row)


def test_a_sheet_of_four_million_repeated_rows_is_refused_before_they_are_read(
    tmp_path: Path,
) -> None:
    """R82 S1: 4000 row elements x 1024 repeats used to exhaust memory."""
    path = _example(tmp_path)
    _edit_table(path, "Nodes", lambda table: _repeated_rows(table, elements=4000, repeat=1024))

    with pytest.raises(DbIntegrityError, match=f"more than {ods_read.MAX_DATA_ROWS} data rows"):
        ods.load_database(path)


def test_the_row_bound_counts_repeats_and_allows_exactly_the_maximum(tmp_path: Path) -> None:
    rows_before = len(ods.load_database(_example(tmp_path)).nodes)
    raw_before = len(ods_read.read_raw(_example(tmp_path)).sheets["Nodes"].rows)
    assert raw_before == rows_before
    fill = ods_read.MAX_DATA_ROWS - raw_before

    def _at_bound(table: Any) -> None:
        _repeated_rows(
            table, elements=fill // ods_read.MAX_ROW_REPEAT, repeat=ods_read.MAX_ROW_REPEAT
        )
        _repeated_rows(table, elements=1, repeat=fill % ods_read.MAX_ROW_REPEAT)

    at_bound = _example(tmp_path)
    _edit_table(at_bound, "Nodes", _at_bound)
    assert len(ods_read.read_raw(at_bound).sheets["Nodes"].rows) == ods_read.MAX_DATA_ROWS

    _edit_table(at_bound, "Nodes", lambda table: _repeated_rows(table, elements=1, repeat=1))
    with pytest.raises(DbIntegrityError, match="data rows") as excinfo:
        ods_read.read_raw(at_bound)
    assert excinfo.value.cell == f"Nodes.A{ods_read.MAX_DATA_ROWS + 2}"


# ---------------------------------------------------------------------------
# R81 T13-T19, T22: scan arithmetic at its edges.
# ---------------------------------------------------------------------------


def _drawn(**attrs: Any) -> Any:
    cell = odf_table.TableCell(**attrs)
    cell.addElement(_rect("d"))
    return cell


def test_a_drawing_in_the_last_kept_column_is_a_shape_not_a_cell() -> None:
    """T13: the cell ends exactly at the first column mesh does not keep."""
    table = _table(_row(odf_table.TableCell(numbercolumnsrepeated=2), _drawn()))

    assert content_scan.scan_content(table, 3) == content_scan.ContentScan(
        column=None, row=None, count=0, shapes=1
    )


def test_drawings_count_once_per_repeated_column_and_row() -> None:
    """T14: 2 columns x 3 rows of one drawing each."""
    table = _table(_row(_drawn(numbercolumnsrepeated=2), numberrowsrepeated=3))

    assert content_scan.scan_content(table, 5) == content_scan.ContentScan(
        column=None, row=None, count=0, shapes=6
    )


def _covered(**attrs: Any) -> Any:
    hidden = odf_table.CoveredTableCell(valuetype="string", **attrs)
    hidden.addElement(P(text="hidden"))
    return hidden


def test_hidden_values_count_once_per_repeated_column_and_row() -> None:
    """T15: 2 covered columns x 3 rows, all left of the first column."""
    table = _table(
        _row(_text_cell("merged"), _covered(numbercolumnsrepeated=2), numberrowsrepeated=3)
    )

    assert content_scan.scan_content(table, 5) == content_scan.ContentScan(
        column=1, row=1, count=0, hidden=6
    )


def test_comments_count_once_per_repeated_column_and_row() -> None:
    """T16: 3 commented columns x 2 rows, below the header row."""
    commented = odf_table.TableCell(numbercolumnsrepeated=3)
    commented.addElement(_comment("c"))
    table = _table(_row(odf_table.TableCell()), _row(commented, numberrowsrepeated=2))

    assert content_scan.scan_content(table, 5) == content_scan.ContentScan(
        column=0, row=2, count=0, comments=6
    )


def test_a_formula_a_merge_hid_is_a_hidden_value() -> None:
    """T17: a covered cell holding only a formula."""
    table = _table(_row(_text_cell("merged"), odf_table.CoveredTableCell(formula="of:=1")))

    assert content_scan.scan_content(table, 5) == content_scan.ContentScan(
        column=1, row=1, count=0, hidden=1
    )


def test_whitespace_between_sheet_shapes_is_not_a_shape() -> None:
    """T18: a pretty-printed table:shapes holds text nodes between its drawings."""
    shapes = odf_table.Shapes()
    shapes.addText("\n  ", check_grammar=False)
    shapes.addElement(_rect("page note"))
    shapes.addText("\n", check_grammar=False)
    table = _table(_row(odf_table.TableCell()))
    table.insertBefore(shapes, table.firstChild)

    assert content_scan.scan_content(table, 5) == content_scan.ContentScan(
        column=None, row=None, count=0, shapes=1
    )


def test_a_zero_repeat_counts_as_one() -> None:
    """T19: repeated="0" on a cell or a row still takes one column or row."""
    zero_column = _text_cell("a")
    zero_column.setAttribute("numbercolumnsrepeated", "0")
    zero_row = _row(zero_column, _text_cell("x"))
    zero_row.setAttribute("numberrowsrepeated", "0")
    table = _table(zero_row, _row(odf_table.TableCell(), _text_cell("y")))

    assert content_scan.scan_content(table, 1) == content_scan.ContentScan(column=1, row=1, count=2)


def test_a_heading_paragraph_is_cell_text() -> None:
    """T22: a cell may hold text:h, not only text:p."""
    cell = odf_table.TableCell()
    cell.addElement(H(outlinelevel=1, text="title"))

    assert ods_cells.extract_cell(cell).paragraph_text == "title"


# ---------------------------------------------------------------------------
# R82 T15: header cells are stripped and trailing blank ones dropped.
# ---------------------------------------------------------------------------


def test_a_padded_legacy_nodes_header_with_trailing_blanks_keeps_its_legacy_width() -> None:
    names = schema.NODES_SHEET_SPEC.column_names()
    legacy = [f"  {name} " for name in names[:-1]]

    width = ods.schema_width_for_header("Nodes", [*legacy, "", "  "])

    assert names[-1] == "device_id"
    assert width == len(names) - 1


def test_a_legacy_keys_header_with_trailing_blank_cells_still_loads() -> None:
    names = schema.KEYS_SHEET_SPEC.column_names()
    assert names[-1] == "origin"
    sheet = ods_read.SheetData(name="Keys", header=(*names[:-1], "", " "), rows=())

    ods._check_header(sheet, schema.KEYS_SHEET_SPEC)

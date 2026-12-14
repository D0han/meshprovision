"""Find what a sheet holds that a save would delete, without expanding repeats.

Split out of :mod:`meshprovision.db.ods_read` for size. Every save rebuilds the
database from the ``Nodes`` and ``Keys`` columns alone (see
:func:`meshprovision.db.ods_write.build_document`), so anything else in the file is
gone after it: a value right of a sheet's last column, a whole other sheet, a
drawing, the content a merge hid, and a comment (except the column descriptions mesh
itself writes on the header row). :func:`scan_content` counts each kind;
:mod:`meshprovision.db.ods` turns the counts into an ``extra_content`` warning and
the write refusal.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final

from odf import office as odf_office
from odf import table as odf_table

from meshprovision.db.ods_cells import (
    COVERED_CELL_QNAME,
    TABLE_CELL_QNAME,
    CellValue,
    extract_cell,
    int_attr,
    is_element,
)

__all__ = ["ContentScan", "scan_content"]

_SHAPES_QNAME: Final[tuple[str, str]] = (odf_table.TABLENS, "shapes")
_DRAWNS: Final[str] = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"
_ANNOTATION_QNAME: Final[tuple[str, str]] = (odf_office.OFFICENS, "annotation")
_HEADER_ROW: Final[int] = 1


@dataclass(frozen=True, slots=True)
class ContentScan:
    """Where a sheet holds content a save would delete, counted without expanding repeats.

    Attributes:
        column: 0-based column index of the first cell holding any of it
            (row order), or ``None`` when only :attr:`shapes` were found.
        row: Its 1-based ODS row number, or ``None`` likewise.
        count: How many cells at or right of the given column hold
            content, repeats included.
        shapes: How many drawing objects (a shape, an image, a chart) sit
            on the sheet itself or are anchored left of the given column.
        hidden: How many cells left of the given column a merge hid while
            they still hold a value or a formula.
        comments: How many comments (``office:annotation``) the sheet holds,
            besides the ones on the header row left of the given column,
            which are mesh's own column descriptions.
    """

    column: int | None
    row: int | None
    count: int
    shapes: int = 0
    hidden: int = 0
    comments: int = 0


@dataclass(frozen=True, slots=True)
class _CellFinding:
    """What one cell element (once, before any repeat) holds that a save would delete."""

    outside: int = 0
    hidden: int = 0
    comments: int = 0
    shapes: int = 0
    column: int | None = None


def _holds_content(cell: CellValue) -> bool:
    """Whether a cell holds anything: non-blank text or any formula."""
    return bool(cell.text.strip() or cell.paragraph_text.strip() or cell.formula)


def _count_drawings(cell_elem: Any) -> int:
    """Count the ``draw:*`` objects anchored to one cell."""
    return sum(
        1 for child in cell_elem.childNodes if is_element(child) and child.qname[0] == _DRAWNS
    )


def _count_comments(cell_elem: Any) -> int:
    """Count the comments (``office:annotation``) on one cell."""
    return sum(
        1
        for child in cell_elem.childNodes
        if is_element(child) and child.qname == _ANNOTATION_QNAME
    )


def _count_sheet_shapes(table_elem: Any) -> int:
    """Count the drawing objects in a sheet's ``table:shapes`` (those not anchored to a cell)."""
    return sum(
        1
        for shapes in table_elem.childNodes
        if is_element(shapes) and shapes.qname == _SHAPES_QNAME
        for child in shapes.childNodes
        if is_element(child)
    )


def _cell_finding(
    cell_elem: Any, column: int, end: int, first_column: int, row: int
) -> _CellFinding:
    """Classify one cell element spanning columns ``column`` to ``end`` (exclusive).

    At or right of ``first_column``, a value, a formula or an anchored drawing makes
    the cell :attr:`_CellFinding.outside`. Left of it, an anchored drawing is a
    shape, and a covered cell (a merge's hidden part) holding a value or a formula
    is :attr:`_CellFinding.hidden`, since mesh reads the merged cell, never what it hid.
    A comment counts anywhere but on the header row left of ``first_column``.
    """
    repeat = end - column
    drawings = _count_drawings(cell_elem)
    has_value = _holds_content(extract_cell(cell_elem))
    outside = hidden = shapes = 0
    if end > first_column and (has_value or drawings):
        outside = end - max(column, first_column)
    elif column < first_column:
        shapes = drawings * repeat
        if has_value and cell_elem.qname == COVERED_CELL_QNAME:
            hidden = min(end, first_column) - column
    own_header = row == _HEADER_ROW and column < first_column
    comments = 0 if own_header else _count_comments(cell_elem) * repeat
    located = outside or hidden or comments
    return _CellFinding(
        outside=outside,
        hidden=hidden,
        comments=comments,
        shapes=shapes,
        column=(max(column, first_column) if outside else column) if located else None,
    )


def scan_content(table_elem: Any, first_column: int) -> ContentScan | None:
    """Find everything a save would delete from one sheet, in any row.

    Unlike :func:`meshprovision.db.ods_read._read_sheet`, nothing is capped and no
    blank-row gap is refused: row and column repeat counts are only added up, never
    expanded, so the walk costs one step per XML element however large a repeat is
    (each read at most :data:`~meshprovision.db.ods_cells.MAX_REPEAT`, which keeps a
    hostile file's counts small enough to print),
    and finds a value past :data:`~meshprovision.db.ods_read.MAX_COLUMNS` columns or
    below any run of blank rows (LibreOffice sheets are 1024 columns wide). Covered
    cells right of ``first_column`` count like any other; see :func:`_cell_finding`
    for the rest.

    Args:
        table_elem: The odfpy ``Table`` element.
        first_column: 0-based index of the first column mesh does not keep (0 for a
            sheet mesh does not keep at all).

    Returns:
        The first such cell and every count, or ``None`` when there is nothing.
    """
    first: tuple[int, int] | None = None
    outside = hidden = comments = 0
    shapes = _count_sheet_shapes(table_elem)
    row_number = 1
    for row_elem in table_elem.getElementsByType(odf_table.TableRow):
        row_repeat = max(int_attr(row_elem, "numberrowsrepeated", default=1), 1)
        column = 0
        for child in row_elem.childNodes:
            if not is_element(child) or child.qname not in (TABLE_CELL_QNAME, COVERED_CELL_QNAME):
                continue
            end = column + max(int_attr(child, "numbercolumnsrepeated", default=1), 1)
            found = _cell_finding(child, column, end, first_column, row_number)
            outside += found.outside * row_repeat
            hidden += found.hidden * row_repeat
            comments += found.comments * row_repeat
            shapes += found.shapes * row_repeat
            if first is None and found.column is not None:
                first = (found.column, row_number)
            column = end
        row_number += row_repeat
    if first is None and not shapes:
        return None
    return ContentScan(
        column=first[0] if first is not None else None,
        row=first[1] if first is not None else None,
        count=outside,
        shapes=shapes,
        hidden=hidden,
        comments=comments,
    )

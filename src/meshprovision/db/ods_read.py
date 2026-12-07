"""Low-level odfpy reader for the ``Nodes``/``Keys`` ODS database.

This is the only place in the project that reads an ODS file's raw sheet
contents via ``odfpy``, treating every cell defensively as an explicit
string -- see :func:`_extract_cell`. It has no knowledge of
:mod:`meshprovision.db.schema`: validating and coercing this module's raw
:class:`DatabaseData` into a fully-typed database is
:mod:`meshprovision.db.ods`'s job, and building/writing an ODS document is
:mod:`meshprovision.db.ods_write`'s.

The ``valuetype``/``stringvalue``/``formula`` attribute names used below
were confirmed against odfpy's own attribute-name conversion for the
corresponding ``table:*`` grammar, not guessed -- see
:mod:`meshprovision.db.ods_write`'s docstring for how the file each of
these later reads back was itself built and verified.

odfpy is never trusted to report a damaged file: :func:`_preflight`
checks the zip and every XML part odfpy will parse before it sees them,
and :func:`_refuse_odfpy_print` turns the failures odfpy only prints
(and otherwise swallows) into errors.
"""

from __future__ import annotations

import io
import os
import xml.parsers.expat
import xml.sax
import xml.sax.handler
import xml.sax.xmlreader
import zipfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final, NoReturn

import defusedxml
import defusedxml.ElementTree
import defusedxml.sax
from odf import load as odf_load
from odf import opendocument, teletype
from odf import table as odf_table
from odf import text as odf_text
from odf.element import Node

from meshprovision.errors import DbIntegrityError, DbReadError, SchemaError

__all__ = [
    "MAX_BLANK_ROWS",
    "MAX_COLUMNS",
    "MAX_DOCUMENT_SPACES",
    "MAX_ROW_REPEAT",
    "MAX_SPACE_RUN",
    "MAX_UNPACKED_BYTES",
    "MAX_XML_DEPTH",
    "CellValue",
    "ContentScan",
    "DatabaseData",
    "SheetData",
    "read_db_file",
    "read_raw",
]

MAX_COLUMNS: Final[int] = 256
"""Upper bound on columns read per row, guarding against a runaway repeat count."""

MAX_BLANK_ROWS: Final[int] = 64
"""Maximum consecutive blank data rows read before stopping."""

MAX_ROW_REPEAT: Final[int] = 1024
"""Above this ``table:number-rows-repeated`` count, a blank row is treated as
LibreOffice's giant trailing filler row and read stops immediately."""

MAX_UNPACKED_BYTES: Final[int] = 64 * 1024 * 1024
"""Upper bound on the summed uncompressed size of an ODF zip's members.

A real fleet database unpacks to well under a megabyte; the cap keeps a
small crafted file from inflating to gigabytes in memory (a zip bomb).
The sizes are the ones the zip's central directory declares, which
:mod:`zipfile` enforces by cutting a member off there. The members are
read in :data:`_READ_CHUNK`-byte pieces (see :func:`_read_members`): read
whole, a member declaring 100 bytes would first inflate completely in
memory, and only then be cut off and fail its CRC check."""

MAX_SPACE_RUN: Final[int] = 4096
"""Upper bound on one ``<text:s text:c="N"/>`` run of spaces.

odfpy's text extraction expands the run to ``N`` spaces in memory; a cell
in this database never holds more than a few."""

MAX_DOCUMENT_SPACES: Final[int] = 1024 * 1024
"""Upper bound on the spaces all ``<text:s>`` runs in one XML part expand to."""

_READ_CHUNK: Final[int] = 64 * 1024
"""How many decompressed bytes :func:`_read_members` reads from a member at a time."""

_ZIP_METHODS: Final[frozenset[int]] = frozenset({zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED})
"""The compression methods an ODF file uses; any other is refused unread."""

MAX_XML_DEPTH: Final[int] = 256
"""Upper bound on element nesting in an ODF XML part.

LibreOffice writes about a dozen levels; odfpy walks the tree recursively,
so a much deeper part would raise ``RecursionError`` instead of a clean
error."""

_MANIFEST_PART: Final[str] = "META-INF/manifest.xml"
_CONTENT_PART: Final[str] = "content.xml"
_MANIFEST_NS: Final[str] = "urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"
_ODFPY_XML_PARTS: Final[frozenset[str]] = frozenset(
    {"content.xml", "styles.xml", "meta.xml", "settings.xml"}
)
"""The part names odfpy parses as XML (at the root and in ``Object N/``)."""

_REPAIR_HINT: Final[str] = (
    "The file was damaged outside mesh (an interrupted copy, a sync tool, an editor "
    "other than LibreOffice). Nothing was read from it. `mesh db backup --list` shows "
    "the backups `mesh db restore` can put back."
)

_TABLE_CELL_QNAME: Final[tuple[str, str]] = (odf_table.TABLENS, "table-cell")
_COVERED_CELL_QNAME: Final[tuple[str, str]] = (odf_table.TABLENS, "covered-table-cell")
_SHAPES_QNAME: Final[tuple[str, str]] = (odf_table.TABLENS, "shapes")
_DRAWNS: Final[str] = "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0"


@dataclass(frozen=True, slots=True)
class CellValue:
    """One cell's raw, defensively-extracted content.

    Attributes:
        text: The cell's display text -- from ``office:string-value`` when
            the cell is explicitly typed as a string, otherwise from the
            extracted paragraph text.
        formula: The cell's ``table:formula`` attribute, when present.
        value_type: The cell's ``table:value-type`` attribute, when
            present (for example ``"string"``, ``"float"``, ``"date"``).
        paragraph_text: The cell's own extracted paragraph text (see
            :func:`_cell_own_text`), always populated regardless of
            :attr:`value_type` -- unlike :attr:`text`, this is exactly
            what a human sees on screen for the cell, and is what a
            text-kind column's caller prefers instead of the
            ``office:string-value``-cached :attr:`text`: XML attribute-value
            normalization silently turns a literal tab in
            ``office:string-value`` into a space on the next parse, a
            corruption the paragraph's own ``text:tab`` run does not
            suffer. Not preferred generically for every column, because a
            formula-bearing column (for example ``key_ref``) must keep
            reading its cached *result* text, never a stale on-screen
            paragraph.
    """

    text: str
    formula: str | None = None
    value_type: str | None = None
    paragraph_text: str = ""


@dataclass(frozen=True, slots=True)
class SheetData:
    """One sheet's raw header and data rows.

    Attributes:
        name: The sheet name.
        header: The header row's cell texts, in column order.
        rows: The data rows (header excluded), each a tuple of
            :class:`CellValue` in column order.
        first_data_row: The 1-based ODS row number of ``rows[0]``.
        content_outside: What :func:`read_raw` found at or right of the
            sheet's ``schema_widths`` column (every cell, for a sheet not
            named there), or ``None`` when there is none or it was not
            asked to look.
    """

    name: str
    header: tuple[str, ...]
    rows: tuple[tuple[CellValue, ...], ...]
    first_data_row: int = 2
    content_outside: ContentScan | None = None


@dataclass(frozen=True, slots=True)
class ContentScan:
    """Where a sheet holds content past a given column, counted without expanding repeats.

    Attributes:
        column: 0-based column index of the first such cell (row order),
            or ``None`` when only :attr:`shapes` were found.
        row: Its 1-based ODS row number, or ``None`` likewise.
        count: How many cells hold content there, repeats included.
        shapes: How many drawing objects (a shape, an image, a chart) sit
            on the sheet itself or are anchored left of the given column.
    """

    column: int | None
    row: int | None
    count: int
    shapes: int = 0


@dataclass(frozen=True, slots=True)
class DatabaseData:
    """The raw contents of every sheet in one ODS file.

    Attributes:
        path: Path to the ODS file that was read.
        sheets: Every sheet found, keyed by sheet name.
    """

    path: Path
    sheets: Mapping[str, SheetData]


def _int_attr(elem: Any, name: str, *, default: int) -> int:
    """Read an integer-valued ODF attribute, tolerating absence/garbage.

    Args:
        elem: The odfpy element to read from.
        name: The attribute's Python-side (no-hyphen) name.
        default: Value to use when the attribute is absent or unparsable.

    Returns:
        The parsed integer, or ``default``.
    """
    raw = elem.getAttribute(name)
    if raw is None:
        return default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


_PARAGRAPH_QNAMES: Final[frozenset[tuple[str, str]]] = frozenset(
    {(odf_text.TEXTNS, "p"), (odf_text.TEXTNS, "h")}
)
"""``text:p``/``text:h`` -- the only children of a cell that hold its own text.

A cell can also carry an ``office:annotation`` (a Calc comment) and, once
LibreOffice has touched the file, ``draw:*`` shapes anchoring that
comment's on-screen box. Neither is part of the cell's value, so
:func:`_cell_own_text` walks only these direct children instead of
recursing into the whole cell.
"""


def _cell_own_text(cell_elem: Any) -> str:
    r"""Extract a cell's own text, ignoring any attached comment.

    ``teletype.extractText`` recurses into *every* descendant, comment
    included -- harmless for a file this project wrote (whose header
    cells carry their column description as an ``office:annotation``,
    see :func:`meshprovision.db.ods_write._build_header_row`) only because
    ``_extract_cell`` prefers the cached ``office:string-value`` and never
    reaches this function for that cell. LibreOffice, on saving the file
    back, drops that cached ``office:string-value`` (it uses
    ``calcext:value-type`` instead) and reorders the annotation ahead of
    the text paragraph, so a plain "open, resize a column, save"
    round-trip through Calc used to make every touched cell's fallback
    path read as ``annotation-text + own-text`` -- for a header cell, the
    column's entire description prepended to its name. Reading only the
    cell's direct ``text:p``/``text:h`` children (still run through
    ``teletype.extractText`` each, since that is what correctly unwraps
    ``text:s``/``text:tab``/``text:line-break`` runs *within* one
    paragraph) fixes both the header and a hand-added comment on a data
    cell silently corrupting that cell's value.

    Args:
        cell_elem: The odfpy ``TableCell`` element.

    Returns:
        The cell's own paragraphs, joined with ``"\\n"`` (a cell written
        as several ``text:p`` children is a multi-line value).
    """
    paragraphs = [
        teletype.extractText(child)
        for child in cell_elem.childNodes
        if getattr(child, "nodeType", None) == Node.ELEMENT_NODE
        and child.qname in _PARAGRAPH_QNAMES
    ]
    return "\n".join(paragraphs)


def _extract_cell(cell_elem: Any) -> CellValue:
    """Defensively extract one ``table:table-cell``'s content.

    Prefers the cached ``office:string-value`` when the cell is
    explicitly typed as a string; otherwise falls back to the cell's own
    extracted paragraph text (see :func:`_cell_own_text`), which is what
    a numeric/date-typed cell (one LibreOffice may have coerced) still
    yields.

    Args:
        cell_elem: The odfpy ``TableCell`` element.

    Returns:
        The extracted :class:`CellValue`.
    """
    value_type: str | None = cell_elem.getAttribute("valuetype")
    formula: str | None = cell_elem.getAttribute("formula")
    string_value: str | None = cell_elem.getAttribute("stringvalue")
    own_text = _cell_own_text(cell_elem)
    text = string_value if value_type == "string" and string_value is not None else own_text
    return CellValue(text=text, formula=formula, value_type=value_type, paragraph_text=own_text)


def _read_row_cells(row_elem: Any) -> tuple[CellValue, ...]:
    """Read one row's cells, in document order, expanding column repeats.

    Iterates the row's direct children so ``table:table-cell`` and
    ``table:covered-table-cell`` elements are read in the interleaved
    order they actually appear, capped at :data:`MAX_COLUMNS` total.

    Args:
        row_elem: The odfpy ``TableRow`` element.

    Returns:
        The row's cells, in column order.
    """
    cells: list[CellValue] = []
    for child in row_elem.childNodes:
        if len(cells) >= MAX_COLUMNS:
            break
        if getattr(child, "nodeType", None) != Node.ELEMENT_NODE:
            continue
        qname = child.qname
        if qname == _COVERED_CELL_QNAME:
            repeat = _int_attr(child, "numbercolumnsrepeated", default=1)
            cells.extend(CellValue(text="") for _ in range(min(repeat, MAX_COLUMNS - len(cells))))
        elif qname == _TABLE_CELL_QNAME:
            cell_value = _extract_cell(child)
            repeat = _int_attr(child, "numbercolumnsrepeated", default=1)
            cells.extend(cell_value for _ in range(min(repeat, MAX_COLUMNS - len(cells))))
    return tuple(cells)


def _is_blank(cells: Sequence[CellValue], width: int | None) -> bool:
    """Whether a row's first ``width`` cells (every cell, for ``None``) are all blank."""
    return all(not cell.text.strip() for cell in cells[:width])


def _has_data_below(row_elems: Sequence[Any], index: int, width: int | None) -> bool:
    """Whether any row after ``row_elems[index]`` holds a non-blank cell.

    Args:
        row_elems: The sheet's raw ``table:table-row`` elements.
        index: Index, within ``row_elems``, of the row just processed --
            the rows checked start at ``index + 1``.
        width: How many leading columns count (see :func:`_read_sheet`).

    Returns:
        ``True`` if any remaining row has at least one non-blank cell
        among those columns.
    """
    return any(
        not _is_blank(_read_row_cells(remaining), width) for remaining in row_elems[index + 1 :]
    )


def _gap_error(name: str, ods_row: int) -> DbIntegrityError:
    """Build the "blank-row gap with real data still below it" error.

    Args:
        name: The sheet's name.
        ods_row: The 1-based ODS row number where the blank-row gap
            starts.

    Returns:
        The constructed :class:`DbIntegrityError`, not yet raised.
    """
    return DbIntegrityError(
        f"{name} sheet has a run of more than {MAX_BLANK_ROWS} consecutive "
        f"blank rows starting at row {ods_row}, with real data still below "
        "it; stopped reading there rather than risk silently dropping it.",
        sheet=name,
        cell=f"{name}.A{ods_row}",
        hint=(
            "Open the file in LibreOffice Calc and delete the blank row "
            "block (Select rows -> Delete Rows, not just Delete Contents), "
            "then re-run `mesh db verify`."
        ),
    )


def _read_sheet(name: str, table_elem: Any, width: int | None = None) -> SheetData:
    """Read one ``table:table`` element into a :class:`SheetData`.

    Args:
        name: The sheet's name.
        table_elem: The odfpy ``Table`` element.
        width: The sheet's schema column count. A run of blank rows
            longer than :data:`MAX_BLANK_ROWS` is refused only when a row
            below it holds something in its first ``width`` cells; what
            lies right of them is extra content, which
            :func:`_scan_content` reports instead. ``None`` looks at
            every cell.

    Returns:
        The sheet's header and data rows.

    Raises:
        DbIntegrityError: If a run of more than :data:`MAX_BLANK_ROWS`
            consecutive blank rows is hit with non-blank rows still
            following it below -- whether that run is encoded as many
            separate blank row elements or as one element with a large
            ``table:number-rows-repeated`` count (including one above
            :data:`MAX_ROW_REPEAT`) -- see :data:`MAX_BLANK_ROWS`'s own
            docstring for why this can never be silently truncated.
    """
    row_elems = table_elem.getElementsByType(odf_table.TableRow)
    if not row_elems:
        return SheetData(name=name, header=(), rows=())

    header = tuple(cell.text for cell in _read_row_cells(row_elems[0]))

    data_rows: list[tuple[CellValue, ...]] = []
    consecutive_blank = 0
    gap_start = 0  # ODS row number of the current blank run's first row
    for index, row_elem in enumerate(row_elems[1:], start=1):
        cells = _read_row_cells(row_elem)
        # The run is counted over every cell, so rows holding only extra
        # content (notes right of the schema) never form a gap that would
        # skip a real row below them; only the "anything real below?"
        # test is limited to the schema columns.
        is_blank = _is_blank(cells, None)
        repeat = _int_attr(row_elem, "numberrowsrepeated", default=1)

        if is_blank and repeat > MAX_ROW_REPEAT:
            if _has_data_below(row_elems, index, width):
                raise _gap_error(name, gap_start if consecutive_blank else len(data_rows) + 2)
            # LibreOffice's giant trailing filler row: treat as end-of-data.
            break

        count = min(repeat, MAX_ROW_REPEAT)
        exhausted = False
        for _ in range(count):
            if is_blank:
                if consecutive_blank == 0:
                    gap_start = len(data_rows) + 2  # +1 header, +1 for 1-indexing
                consecutive_blank += 1
                if consecutive_blank > MAX_BLANK_ROWS:
                    exhausted = True
                    break
            else:
                consecutive_blank = 0
            data_rows.append(cells)
        if exhausted:
            # A blank-row gap this long is exactly what an ordinary Calc
            # edit (delete a block of rows' contents, or insert rows to
            # make room) produces -- LibreOffice writes it as a single
            # <table:table-row table:number-rows-repeated="N"> element,
            # and real data can genuinely still follow it below. A gap
            # with nothing real below it (a trailing block of deleted
            # rows, which this project's own sorted writes always push to
            # the front, but a hand-edit could still leave trailing) is
            # harmless to stop at, same as before -- so only refuse when
            # something non-blank is actually waiting past the gap.
            if _has_data_below(row_elems, index, width):
                raise _gap_error(name, gap_start)
            break

    return SheetData(name=name, header=header, rows=tuple(data_rows))


def _holds_content(cell: CellValue) -> bool:
    """Whether a cell holds anything: non-blank text or any formula."""
    return bool(cell.text.strip() or cell.paragraph_text.strip() or cell.formula)


def _is_element(node: Any) -> bool:
    """Whether an odfpy node is an element (not text or a comment)."""
    return bool(getattr(node, "nodeType", None) == Node.ELEMENT_NODE)


def _cell_elem_holds_content(cell_elem: Any) -> bool:
    """Whether a ``table-cell`` or ``covered-table-cell`` holds anything a save would drop.

    Its text or formula (a covered cell keeps the contents a merge hid),
    or a drawing object anchored to it (``draw:frame`` for an image or a
    text box, any other ``draw:*`` shape). A comment is not content:
    LibreOffice writes one as an ``office:annotation``, shown or not.
    """
    return _holds_content(_extract_cell(cell_elem)) or _count_drawings(cell_elem) > 0


def _count_drawings(cell_elem: Any) -> int:
    """Count the ``draw:*`` objects anchored to one cell."""
    return sum(
        1 for child in cell_elem.childNodes if _is_element(child) and child.qname[0] == _DRAWNS
    )


def _count_sheet_shapes(table_elem: Any) -> int:
    """Count the drawing objects in a sheet's ``table:shapes`` (those not anchored to a cell)."""
    return sum(
        1
        for shapes in table_elem.childNodes
        if _is_element(shapes) and shapes.qname == _SHAPES_QNAME
        for child in shapes.childNodes
        if _is_element(child)
    )


def _scan_content(table_elem: Any, first_column: int) -> ContentScan | None:
    """Find every cell at or right of ``first_column`` that holds content, in any row.

    Unlike :func:`_read_sheet`, nothing is capped and no blank-row gap is
    refused: row and column repeat counts are only added up, never
    expanded, so the walk costs one step per XML element however large a
    repeat is, and finds a value past :data:`MAX_COLUMNS` columns or below
    any run of blank rows (LibreOffice sheets are 1024 columns wide).
    Covered cells (the hidden part of a merge) count like any other, and
    every drawing object on the sheet does too: in :attr:`ContentScan.count`
    when anchored to a cell at or right of ``first_column``, else in
    :attr:`ContentScan.shapes`.

    Args:
        table_elem: The odfpy ``Table`` element.
        first_column: 0-based index of the first column to look at.

    Returns:
        The first such cell, the total count and the other drawing
        objects, or ``None`` when there is none of either.
    """
    first: tuple[int, int] | None = None
    count = 0
    shapes = _count_sheet_shapes(table_elem)
    row_number = 1
    for row_elem in table_elem.getElementsByType(odf_table.TableRow):
        row_repeat = max(_int_attr(row_elem, "numberrowsrepeated", default=1), 1)
        column = 0
        for child in row_elem.childNodes:
            if getattr(child, "nodeType", None) != Node.ELEMENT_NODE:
                continue
            if child.qname not in (_TABLE_CELL_QNAME, _COVERED_CELL_QNAME):
                continue
            repeat = max(_int_attr(child, "numbercolumnsrepeated", default=1), 1)
            end = column + repeat
            if end > first_column and _cell_elem_holds_content(child):
                start = max(column, first_column)
                count += (end - start) * row_repeat
                if first is None:
                    first = (start, row_number)
            elif column < first_column:
                # A drawing anchored to a cell mesh keeps is not kept either.
                shapes += _count_drawings(child) * repeat * row_repeat
            column = end
        row_number += row_repeat
    if first is not None:
        return ContentScan(column=first[0], row=first[1], count=count, shapes=shapes)
    if shapes:
        return ContentScan(column=None, row=None, count=0, shapes=shapes)
    return None


def read_db_file(path: Path) -> tuple[bytes, os.stat_result]:
    """Read a database file's bytes and stat in one shot, off the same fd.

    Using ``fstat`` on the fd the bytes were read from means the stat
    describes exactly the inode whose content was read -- not whatever
    happens to be at ``path`` a moment later, which is what closes the
    validate-then-known-good-refresh race this exists for (see
    :func:`meshprovision.db.ods.load_database`).

    Args:
        path: Path to the ``.ods`` file.

    Returns:
        The file's raw bytes and its ``fstat`` result at read time.

    Raises:
        DbReadError: If ``path`` cannot be opened or read (permissions,
            I/O) -- distinct from a file that reads fine but is not
            valid ODF content, which :func:`read_raw` reports instead.
    """
    try:
        with path.open("rb") as fh:
            stat_result = os.fstat(fh.fileno())
            data = fh.read()
    except OSError as exc:
        raise DbReadError(
            f"Could not read {path}: {exc.strerror or exc}",
            hint=(
                "Check the file's owner and permissions (a `sudo mesh …` run leaves it "
                "root-owned: `sudo chown $USER <path>`). The file's content was not examined."
            ),
        ) from exc
    return data, stat_result


class _OdfpyPrintedError(Exception):
    """odfpy tried to print a parse diagnostic instead of raising one."""


def _refuse_odfpy_print(*_args: object, **_kwargs: object) -> NoReturn:
    """Stand-in for ``print`` inside odfpy's loader modules.

    odfpy's loader reports some failures by printing them and carrying on.
    Its only two ``print`` calls on the load path are both replaced (see
    the assignments below this function): ``odf/opendocument.py``'s
    ``__loadxmlparts`` catches an XML part's ``SAXParseException``, prints
    the entire part (the ``Keys`` sheet's private keys included) to
    stdout, and returns whatever was built before the error;
    ``odf/load.py``'s ``LoadParser.startElementNS`` catches an
    ``AttributeError`` building an element, prints it, and carries on.
    Either way rows vanish without an error. Raising here turns both into
    an exception :func:`read_raw` reports. The arguments, which hold the
    part's text, are deliberately dropped. A module-level name lookup, not
    a ``sys.stdout`` swap: redirecting stdout process-wide would also
    swallow (and misread as an odfpy failure) whatever meshtastic's reader
    thread prints while a database is loaded mid-session.

    Raises:
        _OdfpyPrintedError: Always.
    """
    raise _OdfpyPrintedError


# The two print sites: odf/opendocument.py __loadxmlparts (`except
# SAXParseException: print(...)`) and odf/load.py LoadParser.startElementNS
# (`except AttributeError as v: print(...)`).
opendocument.print = _refuse_odfpy_print
odf_load.print = _refuse_odfpy_print


def _unreadable(path: Path, reason: str, *, hint: str | None = _REPAIR_HINT) -> SchemaError:
    """Build the "not a readable ODF spreadsheet" error for ``path``.

    Args:
        path: The database file, named in the message.
        reason: Why, without any of the file's content.
        hint: The operator hint.

    Returns:
        The constructed :class:`SchemaError`, not yet raised.
    """
    return SchemaError(f"{path} is not a readable ODF spreadsheet: {reason}", hint=hint)


def _keeps_bytes(part: str) -> bool:
    """Whether :func:`_preflight` checks ``part`` as XML, so its bytes are kept."""
    return part == _MANIFEST_PART or part.rsplit("/", 1)[-1] in _ODFPY_XML_PARTS


def _read_members(path: Path, archive: zipfile.ZipFile) -> dict[str, bytes]:
    """Read every member of the ODF zip in bounded pieces.

    Each piece inflates at most :data:`_READ_CHUNK` bytes, and :mod:`zipfile`
    stops a member at its declared size, which :func:`_preflight` has
    already capped: a member lying about its size fails its CRC check
    without first inflating past what it declared.

    Args:
        path: The database file, named in any error.
        archive: The opened ODF zip.

    Returns:
        The decompressed bytes of the members :func:`_preflight` checks
        as XML (the manifest and odfpy's parts), by name.

    Raises:
        SchemaError: If a member uses a compression method other than
            stored or deflated, or cannot be decompressed.
    """
    kept: dict[str, bytes] = {}
    for info in archive.infolist():
        if info.compress_type not in _ZIP_METHODS:
            raise _unreadable(
                path,
                f"{info.filename} uses zip compression method {info.compress_type}, "
                "which an ODF file never does",
            )
        chunks: list[bytes] = []
        try:
            with archive.open(info) as member:
                while chunk := member.read(_READ_CHUNK):
                    chunks.append(chunk)
        except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError) as exc:
            raise _unreadable(path, f"{info.filename} could not be decompressed ({exc})") from exc
        if _keeps_bytes(info.filename):
            kept[info.filename] = b"".join(chunks)
    return kept


class _TooDeepError(Exception):
    """An XML part nests elements deeper than :data:`MAX_XML_DEPTH`."""


class _TooManySpacesError(Exception):
    """A ``<text:s>`` run, or all of them in one part, would expand past its bound."""


_TEXT_SPACE: Final[tuple[str, str]] = (odf_text.TEXTNS, "s")
_TEXT_SPACE_COUNT: Final[tuple[str, str]] = (odf_text.TEXTNS, "c")


class _DepthLimitedHandler(xml.sax.handler.ContentHandler):
    """A no-op SAX handler that refuses deep nesting and oversized space runs.

    Run with namespaces on, so ``text:s`` is recognized under any prefix.
    """

    def __init__(self) -> None:
        super().__init__()
        self._depth = 0
        self._spaces = 0

    def startElementNS(  # noqa: N802 -- SAX API
        self,
        name: tuple[str | None, str],
        qname: str | None,  # noqa: ARG002
        attrs: Any,
    ) -> None:
        """Count one level down, and the spaces a ``text:s`` expands to.

        Raises:
            _TooDeepError: If the element is nested too deep.
            _TooManySpacesError: If a ``text:s`` count is not a number, is
                over :data:`MAX_SPACE_RUN`, or brings the part's total
                over :data:`MAX_DOCUMENT_SPACES`.
        """
        self._depth += 1
        if self._depth > MAX_XML_DEPTH:
            raise _TooDeepError
        if name == _TEXT_SPACE:
            self._count_spaces(attrs.get(_TEXT_SPACE_COUNT))

    def _count_spaces(self, count: str | None) -> None:
        """Add one ``text:s`` run, read the way odfpy reads it, to the part's total.

        Raises:
            _TooManySpacesError: See :meth:`startElementNS`.
        """
        try:
            run = int(count) if count else 1
        except ValueError:
            raise _TooManySpacesError from None
        self._spaces += max(run, 0)
        if run > MAX_SPACE_RUN or self._spaces > MAX_DOCUMENT_SPACES:
            raise _TooManySpacesError

    def endElementNS(  # noqa: N802 -- SAX API
        self,
        name: tuple[str | None, str],  # noqa: ARG002
        qname: str | None,  # noqa: ARG002
    ) -> None:
        """Count one level up."""
        self._depth -= 1


def _check_well_formed(path: Path, part: str, xml_bytes: bytes) -> None:
    """Parse one XML part strictly, the way odfpy would, but failing loudly.

    Args:
        path: The database file, named in any error.
        part: The part's name, named in any error.
        xml_bytes: The part's bytes.

    Raises:
        SchemaError: If the part is not well-formed XML, uses a
            construct defusedxml forbids (an entity declaration), nests
            elements deeper than :data:`MAX_XML_DEPTH`, or has a
            ``text:s`` run of spaces over :data:`MAX_SPACE_RUN` (or runs
            over :data:`MAX_DOCUMENT_SPACES` in all). The message carries
            the position, never the part's text.
    """
    parser = defusedxml.sax.make_parser()
    parser.setFeature(xml.sax.handler.feature_namespaces, True)
    parser.setContentHandler(_DepthLimitedHandler())
    source = xml.sax.xmlreader.InputSource()
    source.setByteStream(io.BytesIO(xml_bytes))
    try:
        parser.parse(source)
    except _TooDeepError:
        raise _unreadable(
            path, f"{part} nests elements more than {MAX_XML_DEPTH} levels deep"
        ) from None
    except _TooManySpacesError:
        raise _unreadable(
            path,
            f"{part} has a text:s run of spaces that is not a number or over "
            f"{MAX_SPACE_RUN}, or runs over {MAX_DOCUMENT_SPACES} spaces in all",
        ) from None
    except xml.sax.SAXParseException as exc:
        raise _unreadable(
            path,
            f"{part} is not well-formed XML at line {exc.getLineNumber()}, "
            f"column {exc.getColumnNumber()} ({exc.getMessage()})",
        ) from exc
    except defusedxml.DefusedXmlException as exc:
        raise _unreadable(
            path, f"{part} uses a forbidden XML construct ({type(exc).__name__})"
        ) from exc


def _preflight(path: Path, archive: zipfile.ZipFile) -> None:
    """Check the ODF zip before odfpy sees it, for what odfpy would not report.

    Args:
        path: The database file, named in any error.
        archive: The opened ODF zip.

    Raises:
        SchemaError: If the file would unpack to more than
            :data:`MAX_UNPACKED_BYTES`, uses a compression method other
            than stored or deflated, has a member that cannot be
            decompressed, is password-protected, has no ``content.xml``,
            or any XML part odfpy would parse is not well-formed, nested
            deeper than :data:`MAX_XML_DEPTH`, or has an oversized
            ``text:s`` run (see :func:`_check_well_formed`).
    """
    unpacked = sum(info.file_size for info in archive.infolist())
    if unpacked > MAX_UNPACKED_BYTES:
        raise _unreadable(
            path,
            f"it would unpack to {unpacked} bytes, more than the "
            f"{MAX_UNPACKED_BYTES // (1024 * 1024)} MiB a database can hold",
        )
    parts = _read_members(path, archive)
    if _MANIFEST_PART not in parts:
        raise _unreadable(path, f"it has no {_MANIFEST_PART}")
    manifest_bytes = parts[_MANIFEST_PART]
    _check_well_formed(path, _MANIFEST_PART, manifest_bytes)
    manifest = defusedxml.ElementTree.fromstring(manifest_bytes)
    if manifest.find(f".//{{{_MANIFEST_NS}}}encryption-data") is not None:
        raise SchemaError(
            f"{path} is password-protected (an encrypted ODF file); mesh cannot read it.",
            hint=(
                'Open it in LibreOffice Calc, choose File > Save As with "Save with '
                'password" unticked, and protect the file with permissions '
                "(chmod 600) or disk encryption instead."
            ),
        )
    listed = {
        entry.get(f"{{{_MANIFEST_NS}}}full-path", "")
        for entry in manifest.iter(f"{{{_MANIFEST_NS}}}file-entry")
    }
    members = set(archive.namelist())
    if _CONTENT_PART not in listed or _CONTENT_PART not in members:
        raise _unreadable(path, f"it has no {_CONTENT_PART} (the part that holds the sheets)")
    for part in sorted(listed & members):
        if part.rsplit("/", 1)[-1] in _ODFPY_XML_PARTS:
            _check_well_formed(path, part, parts[part])


def read_raw(
    path: Path, *, data: bytes | None = None, schema_widths: Mapping[str, int] | None = None
) -> DatabaseData:
    """Read an ODS file's raw sheet contents, with no schema validation.

    Args:
        path: Path to the ``.ods`` file. Used to name it in any error,
            and to load from disk when ``data`` is not given.
        data: The file's bytes, already read -- when given, parsed
            directly instead of re-opening ``path``. Used by
            :func:`meshprovision.db.ods.parse_database` so the bytes that
            are validated are exactly the bytes read once via
            :func:`read_db_file`.
        schema_widths: Sheet name -> its column count, for the sheets the
            caller keeps. When given, each sheet's
            :attr:`SheetData.content_outside` reports content right of
            that width; a sheet not named is not read into rows at all
            (nor refused for a blank-row gap), only scanned for content
            in every column. ``None`` reads every sheet into rows.

    Returns:
        The raw contents of every sheet found.

    Raises:
        SchemaError: If ``path``/``data`` cannot be parsed as an ODF
            spreadsheet: not a zip, a damaged or missing part, an XML part
            that is not well-formed (named, with its line and column,
            never its text), a password-protected file, or a document
            that is not a spreadsheet. Nothing is ever printed.
    """
    try:
        content = data if data is not None else path.read_bytes()
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            _preflight(path, archive)
        doc = opendocument.load(io.BytesIO(content))
    except _OdfpyPrintedError as exc:
        reason = "odfpy could not parse one of its XML parts"
        if isinstance(exc.__context__, xml.sax.SAXParseException):
            sax = exc.__context__
            reason += (
                f" (line {sax.getLineNumber()}, column {sax.getColumnNumber()}: {sax.getMessage()})"
            )
        raise _unreadable(path, reason) from exc
    except (
        OSError,
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        NotImplementedError,
        xml.parsers.expat.ExpatError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
    ) as exc:
        raise SchemaError(f"{path} is not a readable ODF spreadsheet: {exc}") from exc
    spreadsheet = getattr(doc, "spreadsheet", None)
    if spreadsheet is None:
        raise _unreadable(path, "it is not a spreadsheet document", hint=None)

    sheets: dict[str, SheetData] = {}
    for table_elem in spreadsheet.getElementsByType(odf_table.Table):
        sheet_name: str | None = table_elem.getAttribute("name")
        if sheet_name is None:
            continue
        if schema_widths is None:
            sheets[sheet_name] = _read_sheet(sheet_name, table_elem)
        elif sheet_name in schema_widths:
            sheets[sheet_name] = replace(
                _read_sheet(sheet_name, table_elem, schema_widths[sheet_name]),
                content_outside=_scan_content(table_elem, schema_widths[sheet_name]),
            )
        else:
            sheets[sheet_name] = SheetData(
                name=sheet_name,
                header=(),
                rows=(),
                content_outside=_scan_content(table_elem, 0),
            )
    return DatabaseData(path=path, sheets=sheets)

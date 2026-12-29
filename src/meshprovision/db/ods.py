"""Validation, recomputation, and session layer for the ``Nodes``/``Keys`` ODS database.

Reading an ODS file's raw sheet contents is
:mod:`meshprovision.db.ods_read`'s job; building and writing one is
:mod:`meshprovision.db.ods_write`'s. This module sits between them: it
validates and coerces :mod:`~meshprovision.db.ods_read`'s raw
``DatabaseData`` into a :class:`LoadedDatabase`
(:func:`load_database`/:func:`parse_database`), and :class:`OdsDatabase`
ties a load/modify/save cycle together, calling into
:mod:`~meshprovision.db.ods_write` on :meth:`OdsDatabase.save`.

**Rows are always sorted**, via :func:`meshprovision.db.sorting.sorted_rows`
-- on load (:func:`load_database`), after every in-memory mutation
(:meth:`OdsDatabase.replace`), and on write
(:func:`meshprovision.db.ods_write.build_document`). This means row order
is no longer a hand-editable property of the file: a sheet's rows always
come back in the same canonical order regardless of insertion history or
how a human last arranged them.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import stat
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final, NoReturn

from meshprovision.db import (
    cell_validation,
    header_diff,
    locking,
    ods_read,
    ods_write,
    schema,
    sorting,
)
from meshprovision.db.backups import DEFAULT_RETENTION
from meshprovision.db.known_good import refresh_known_good
from meshprovision.errors import (
    AtomicWriteError,
    DbConcurrentModificationError,
    DbIntegrityError,
    DbReadError,
    DuplicateNodeError,
    MeshprovisionError,
    SchemaError,
)

__all__ = [
    "IntegrityWarning",
    "IntegrityWarningKind",
    "LoadedDatabase",
    "OdsDatabase",
    "database_file_present",
    "database_not_found",
    "load_database",
    "parse_database",
]

_logger = logging.getLogger(__name__)

_TEXT_LIKE_KINDS: Final[frozenset[schema.ColumnKind]] = frozenset(
    {
        schema.ColumnKind.TEXT,
        schema.ColumnKind.NODE_ID,
        schema.ColumnKind.KEY_REF,
        schema.ColumnKind.KEY_REF_LIST,
        schema.ColumnKind.PIN,
        schema.ColumnKind.BASE64_KEY,
        schema.ColumnKind.DEVICE_ID,
    }
)
_COERCED_VALUE_TYPES: Final[frozenset[str]] = frozenset(
    {"float", "percentage", "currency", "date", "time"}
)


class IntegrityWarningKind(StrEnum):
    """What kind of non-fatal integrity problem an :class:`IntegrityWarning` reports."""

    RECOMPUTE = "recompute"
    """A derived cell's cached value disagreed with its recomputed value."""

    COERCED_CELL = "coerced_cell"
    """A text-kind cell was not stored as text, so LibreOffice may have
    coerced its content."""

    EXTRA_CONTENT = "extra_content"
    """The file holds something a save would delete: a sheet other than
    ``Nodes``/``Keys`` with content, a cell right of a sheet's last column,
    a drawing, a value a merge hid, or a comment. Every save rebuilds the
    file from the two schema sheets' columns alone; only the ``notes``
    column is there for the operator's own text."""

    UNRECOGNIZED_VALUE = "unrecognized_value"
    """A cell holds text its column does not know (see
    :attr:`~meshprovision.db.schema.ColumnSpec.problem`); it is kept as typed."""


@dataclass(frozen=True, slots=True)
class IntegrityWarning:
    """One non-fatal integrity problem found while loading a database.

    Attributes:
        sheet: Name of the sheet containing the cell.
        cell: The cell reference, for example ``"Nodes.O3"``.
        column: Name of the affected column.
        cached: The value that was cached in the cell.
        recomputed: The value recomputed from the row's source columns
            (and the value actually used).
        kind: See :class:`IntegrityWarningKind`.
        detail: For :attr:`IntegrityWarningKind.EXTRA_CONTENT`, where the
            content sits, for example ``"sheet 'Inventory', 3 cell(s)"``;
            for :attr:`IntegrityWarningKind.UNRECOGNIZED_VALUE`, what is
            wrong with the value.
    """

    sheet: str
    cell: str
    column: str
    cached: str = ""
    recomputed: str = ""
    kind: IntegrityWarningKind = IntegrityWarningKind.RECOMPUTE
    detail: str = ""

    def message(self) -> str:
        """Render a human-readable summary of this warning.

        Returns:
            For example ``"Nodes.O3: cached private_key_ref value ... disagrees ..."``.
        """
        if self.kind == IntegrityWarningKind.COERCED_CELL:
            return (
                f"{self.cell}: {self.column} is not formatted as text "
                f"(value type {self.cached!r}); LibreOffice may have coerced its content"
            )
        if self.kind == IntegrityWarningKind.EXTRA_CONTENT:
            return (
                f"{self.cell}: content in {self.detail}, which mesh does not keep; "
                "a save would delete it, so commands that write this database refuse it "
                "unless run with --discard-extra-content"
            )
        if self.kind == IntegrityWarningKind.UNRECOGNIZED_VALUE:
            return f"{self.cell}: {self.column} value {self.detail}; it is kept as it is, unused"
        return (
            f"{self.cell}: cached {self.column} value {self.cached!r} disagrees with "
            f"recomputed value {self.recomputed!r}; using the recomputed value"
        )


@dataclass(frozen=True, slots=True)
class LoadedDatabase:
    """The fully validated, recomputed contents of one ODS database.

    Attributes:
        path: Path to the ODS file that was loaded.
        nodes: Every ``Nodes`` sheet row, validated and with derived
            columns already recomputed.
        keys: Every ``Keys`` sheet row, validated and with derived
            columns already recomputed.
        warnings: Every integrity problem found while loading, across
            both sheets.
    """

    path: Path
    nodes: tuple[Mapping[str, str], ...]
    keys: tuple[Mapping[str, str], ...]
    warnings: tuple[IntegrityWarning, ...]


def _tolerated_headers(sheet_spec: schema.SheetSpec) -> tuple[tuple[str, ...], ...]:
    """Build every header shape :func:`_check_header` accepts for one sheet.

    The first entry is the full, current column list. Each further entry
    drops one more trailing ``legacy_optional`` column, stopping at the
    first trailing column that is not ``legacy_optional`` -- so a
    database written before a ``legacy_optional`` column (for example
    ``Keys.origin``) existed still loads, while a genuinely mangled or
    reordered header still fails.

    Args:
        sheet_spec: The sheet to build tolerated header shapes for.

    Returns:
        At least one entry: ``sheet_spec.column_names()`` itself.
    """
    names = sheet_spec.column_names()
    variants = [names]
    while variants[-1] and sheet_spec.column(variants[-1][-1]).legacy_optional:
        variants.append(variants[-1][:-1])
    return tuple(variants)


def _stripped_header(header: Sequence[str]) -> tuple[str, ...]:
    """Strip each header cell and drop trailing blank ones."""
    found = tuple(cell.strip() for cell in header)
    while found and not found[-1]:
        found = found[:-1]
    return found


def _legacy_prefix(sheet_spec: schema.SheetSpec, found: tuple[str, ...]) -> int | None:
    """The width of an older header ``found`` starts with, when operators may follow it.

    Returns:
        The length of the longest :func:`_tolerated_headers` entry that is a
        prefix of ``found`` and drops only
        :attr:`~meshprovision.db.schema.ColumnSpec.appended_after_extra_content`
        columns, or ``None`` when there is none (the full header included).
    """
    for variant in _tolerated_headers(sheet_spec)[1:]:
        dropped = sheet_spec.columns[len(variant) :]
        if found[: len(variant)] == variant and all(
            col.appended_after_extra_content for col in dropped
        ):
            return len(variant)
    return None


def schema_width_for_header(sheet_name: str, header: Sequence[str]) -> int:
    """How many leading columns of a schema sheet are mesh's, judged by its header row.

    The full column count, unless the header is an older layout that stops
    before columns appended since operators could keep their own columns
    right of the last one (``Nodes.device_id``): then only the older
    header's columns are mesh's, and a cell in an appended column's slot is
    extra content -- read as the operator's, never as that column.

    Args:
        sheet_name: ``Nodes`` or ``Keys``.
        header: The sheet's header row cells, as read.

    Returns:
        The width to read rows and scan for extra content with.
    """
    spec = schema.SHEET_SPECS[sheet_name]
    found = _stripped_header(header)
    full = spec.column_names()
    if found[: len(full)] == full:
        return len(full)
    legacy = _legacy_prefix(spec, found)
    return legacy if legacy is not None else len(full)


def _check_header(sheet_data: ods_read.SheetData, sheet_spec: schema.SheetSpec) -> None:
    """Confirm a sheet's header row matches its expected column order.

    Each cell is stripped before comparing, so incidental leading/
    trailing whitespace (an easy hand-edit slip) is not itself a
    mismatch, and trailing extra blank columns are tolerated entirely --
    order is otherwise strict, since the ODF formulas reference fixed
    column letters. Extra titled cells right of the full header load too:
    the content scan reports them as extra_content. A header missing a
    trailing run of
    ``legacy_optional`` columns (see :func:`_tolerated_headers`) is
    tolerated too, so a database written before such a column existed
    still loads.

    Args:
        sheet_data: The sheet's raw data.
        sheet_spec: The expected column layout.

    Raises:
        SchemaError: If the header does not match, with a
            :func:`~meshprovision.db.header_diff.describe_header_mismatch`
            table as the message and a best-guess diagnosis as the hint.
    """
    expected_variants = _tolerated_headers(sheet_spec)
    found = _stripped_header(sheet_data.header)
    if found in expected_variants:
        return
    full = expected_variants[0]
    if found[: len(full)] == full or _legacy_prefix(sheet_spec, found) is not None:
        # Every column in place, then header cells of the operator's own
        # right of the last one: that is content a save would delete, so
        # the load reports it as extra_content (the scan covers row 1)
        # rather than refusing every command. After a shorter legacy
        # header only when the columns it lacks were appended after such
        # operator columns existed (Nodes.device_id); otherwise an added
        # title sits where a schema column belongs (Keys.origin renamed).
        return
    message, hint = header_diff.describe_header_mismatch(
        sheet=sheet_spec.name, found=found, expected=expected_variants[0]
    )
    raise SchemaError(message, sheet=sheet_spec.name, hint=hint)


def _check_headers(raw: ods_read.DatabaseData) -> None:
    """Confirm every present sheet's header matches its schema, in one pass.

    Checking both sheets before loading either row means a database with
    two mangled headers (for example, every cell touched by the same
    LibreOffice save) reports both problems in a single ``mesh db
    verify`` run, rather than making the operator fix ``Nodes`` and
    re-run to discover ``Keys`` is broken too.

    Args:
        raw: The database's raw sheet contents.

    Raises:
        SchemaError: If any present sheet's header does not match its
            schema. Naming every offending sheet when more than one
            fails; :func:`_check_header`'s own error, unchanged, when
            exactly one does.
    """
    problems: list[SchemaError] = []
    for sheet_name, sheet_spec in schema.SHEET_SPECS.items():
        sheet_data = raw.sheets.get(sheet_name)
        if sheet_data is None:
            continue
        try:
            _check_header(sheet_data, sheet_spec)
        except SchemaError as exc:
            problems.append(exc)
    if not problems:
        return
    if len(problems) == 1:
        raise problems[0]
    raise SchemaError(
        "\n\n".join(exc.message for exc in problems),
        hint="\n\n".join(f"{exc.sheet}: {exc.hint}" for exc in problems if exc.hint),
    )


def _row_values(
    sheet_spec: schema.SheetSpec, cells: tuple[ods_read.CellValue, ...], ods_row: int
) -> tuple[dict[str, str], list[IntegrityWarning]]:
    """Build a ``{column_name: text}`` map for one row, flagging likely coercion.

    Args:
        sheet_spec: The sheet's column layout.
        cells: The row's raw cells, in column order.
        ods_row: The row's 1-based ODS row number, used only in the
            coercion warning's cell reference.

    Returns:
        A new ``dict`` of raw cell text, one entry per column in
        ``sheet_spec``, and the list of coercion warnings found in this
        row (not yet logged -- the caller decides whether the row is
        blank before doing that).
    """
    values: dict[str, str] = {}
    coercions: list[IntegrityWarning] = []
    for index, col in enumerate(sheet_spec.columns):
        cell = cells[index] if index < len(cells) else ods_read.CellValue(text="")
        if col.kind in _TEXT_LIKE_KINDS and cell.value_type in _COERCED_VALUE_TYPES:
            coercions.append(
                IntegrityWarning(
                    sheet=sheet_spec.name,
                    cell=f"{sheet_spec.name}.{sheet_spec.letter(col.name)}{ods_row}",
                    column=col.name,
                    cached=cell.value_type or "",
                    kind=IntegrityWarningKind.COERCED_CELL,
                )
            )
        if col.kind is schema.ColumnKind.TEXT:
            # office:string-value survives XML attribute-value
            # normalization for a newline (odfpy escapes it as a
            # character reference) but not a literal tab, which gets
            # silently collapsed to a space on the next parse -- the
            # cell's own <text:p> paragraph does not suffer this, and a
            # plain TEXT column never carries a formula, so there is no
            # cached-result-vs-stale-paragraph concern here the way
            # there is for a formula-bearing column like key_ref.
            values[col.name] = cell.paragraph_text
        else:
            values[col.name] = cell.text
    return values, coercions


def _apply_recompute(
    sheet_spec: schema.SheetSpec,
    validated: Mapping[str, str],
    ods_row: int,
    warnings: list[IntegrityWarning],
) -> dict[str, str]:
    """Recompute every derived column and reconcile it against its cached value.

    A cached value that is empty is silently replaced. A cached value
    that disagrees with the recomputed value produces an
    :class:`IntegrityWarning` (appended to ``warnings`` and logged) --
    either way, the recomputed value is what is used.

    Args:
        sheet_spec: The row's column layout.
        validated: The row's already-validated values.
        ods_row: The row's 1-based ODS row number, used in the warning's
            cell reference.
        warnings: Mutable list warnings are appended to.

    Returns:
        A new ``dict`` combining ``validated`` with every derived
        column's recomputed value.
    """
    merged = dict(validated)
    recomputed = schema.recompute_derived(sheet_spec, validated)
    for column, new_value in recomputed.items():
        cached = validated.get(column, "")
        if cached and cached != new_value:
            warning = IntegrityWarning(
                sheet=sheet_spec.name,
                cell=f"{sheet_spec.name}.{sheet_spec.letter(column)}{ods_row}",
                column=column,
                cached=cached,
                recomputed=new_value,
            )
            warnings.append(warning)
            _logger.warning("%s", warning.message())
        merged[column] = new_value
    return merged


def _unrecognized_values(
    sheet_spec: schema.SheetSpec, validated: Mapping[str, str], ods_row: int
) -> list[IntegrityWarning]:
    """Report every cell of a row holding text its column does not know.

    Args:
        sheet_spec: The row's column layout.
        validated: The row's already-validated values.
        ods_row: The row's 1-based ODS row number, for the cell reference.

    Returns:
        One :attr:`IntegrityWarningKind.UNRECOGNIZED_VALUE` warning per such
        cell, in column order.
    """
    warnings: list[IntegrityWarning] = []
    for col in sheet_spec.columns:
        value = validated.get(col.name, "")
        problem = col.problem(value) if col.problem is not None else None
        if problem is not None:
            warnings.append(
                IntegrityWarning(
                    sheet=sheet_spec.name,
                    cell=f"{sheet_spec.name}.{sheet_spec.letter(col.name)}{ods_row}",
                    column=col.name,
                    cached=value,
                    kind=IntegrityWarningKind.UNRECOGNIZED_VALUE,
                    detail=problem,
                )
            )
    return warnings


def _load_sheet_rows(
    sheet_data: ods_read.SheetData,
    sheet_spec: schema.SheetSpec,
    warnings: list[IntegrityWarning],
) -> tuple[Mapping[str, str], ...]:
    """Validate and recompute every row of one sheet.

    Args:
        sheet_data: The sheet's raw data.
        sheet_spec: The sheet's expected column layout.
        warnings: Mutable list warnings are appended to.

    Returns:
        Every non-blank row, validated and with derived columns
        recomputed.

    Raises:
        SchemaError: If the sheet's header does not match its schema.
        DbValidationError: If any cell fails validation.
    """
    _check_header(sheet_data, sheet_spec)
    records: list[Mapping[str, str]] = []
    ods_row = sheet_data.first_data_row
    for row in sheet_data.rows:
        # Past an older header's width a cell is the operator's, not a column.
        cells = row[: sheet_data.width] if sheet_data.width is not None else row
        raw_values, coercions = _row_values(sheet_spec, cells, ods_row)
        if all(not value.strip() for value in raw_values.values()):
            ods_row += 1
            continue
        for coercion in coercions:
            warnings.append(coercion)
            _logger.warning("%s", coercion.message())
        validated = cell_validation.validate_row(sheet_spec, ods_row, raw_values)
        for unrecognized in _unrecognized_values(sheet_spec, validated, ods_row):
            warnings.append(unrecognized)
            _logger.warning("%s", unrecognized.message())
        records.append(_apply_recompute(sheet_spec, validated, ods_row, warnings))
        ods_row += 1
    return tuple(records)


def _extra_content_warnings(raw: ods_read.DatabaseData) -> list[IntegrityWarning]:
    """Flag content a save would delete: an extra sheet, cells past the last column, and more.

    :func:`meshprovision.db.ods_write.build_document` writes only the
    schema's sheets and columns, so anything else in the file is gone
    after the next save. One warning per sheet, naming its first such
    cell; the scan (:attr:`~meshprovision.db.ods_read.SheetData.content_outside`)
    covers every column and row, past :data:`~meshprovision.db.ods_read.MAX_COLUMNS`
    and below any run of blank rows.

    Args:
        raw: The database's raw sheet contents, read with ``schema_widths``.

    Returns:
        One :attr:`IntegrityWarningKind.EXTRA_CONTENT` warning per sheet
        that holds such content: text or a formula past the last column, a
        drawing object (an image, a text box, a chart), a value a merge hid,
        or a comment other than mesh's own header-row column descriptions
        (see :func:`~meshprovision.db.content_scan.scan_content`). A blank
        cell (LibreOffice's own trailing repeats included, formatted or not),
        an empty merge and an empty extra sheet are not content.
    """
    warnings: list[IntegrityWarning] = []
    for sheet_name, sheet_data in raw.sheets.items():
        found = sheet_data.content_outside
        if found is None:
            continue
        shown = _shown_sheet_name(sheet_name)
        warnings.append(
            IntegrityWarning(
                sheet=shown,
                cell=_extra_content_cell(shown, found),
                column="",
                kind=IntegrityWarningKind.EXTRA_CONTENT,
                detail=_extra_content_detail(shown, found),
            )
        )
    return warnings


SHOWN_SHEET_NAME_MAX_CHARS: Final[int] = 64
"""How much of an extra sheet's name a warning, refusal or ``db verify`` problem shows.

A sheet name comes from the file and has no length limit of its own (only the
file's size bounds it); a longer one is cut to this many characters, the last an
ellipsis."""


def _shown_sheet_name(sheet_name: str) -> str:
    """Cut ``sheet_name`` to :data:`SHOWN_SHEET_NAME_MAX_CHARS` characters for messages."""
    if len(sheet_name) <= SHOWN_SHEET_NAME_MAX_CHARS:
        return sheet_name
    return sheet_name[: SHOWN_SHEET_NAME_MAX_CHARS - 1] + "\u2026"


def _extra_content_cell(sheet_name: str, found: ods_read.ContentScan) -> str:
    """Name the first cell holding extra content, or the sheet when only drawings were found."""
    if found.column is None or found.row is None:
        return sheet_name
    return f"{sheet_name}.{schema.column_letter(found.column)}{found.row}"


def _extra_content_detail(sheet_name: str, found: ods_read.ContentScan) -> str:
    """Describe where a sheet's extra content sits: ``"sheet 'Inventory', 3 cell(s)"``."""
    if sheet_name not in schema.SHEET_SPECS:
        where = f"sheet {sheet_name!r}"
    elif found.count:
        where = f"the {sheet_name} sheet right of its last column"
    else:
        where = f"the {sheet_name} sheet"
    parts = [where]
    if found.count:
        parts.append(f"{found.count} cell(s)")
    if found.hidden:
        parts.append(f"{found.hidden} value(s) hidden by a merge")
    if found.comments:
        parts.append(f"{found.comments} comment(s)")
    if found.shapes:
        parts.append(f"{found.shapes} drawing object(s)")
    return ", ".join(parts)


def _check_unique_node_ids(nodes: Sequence[Mapping[str, str]]) -> None:
    """Confirm no ``node_id`` value repeats across the ``Nodes`` sheet.

    Args:
        nodes: The sheet's validated rows.

    Raises:
        DuplicateNodeError: If a ``node_id`` value appears more than once.
    """
    seen: set[str] = set()
    for row in nodes:
        node_id = row.get("node_id", "")
        if not node_id:
            continue
        if node_id in seen:
            raise DuplicateNodeError(
                f"Duplicate node_id in {schema.NODES_SHEET} sheet: {node_id!r}",
                node_id=node_id,
                sheet=schema.NODES_SHEET,
            )
        seen.add(node_id)


def _check_unique_key_refs(keys: Sequence[Mapping[str, str]]) -> None:
    """Confirm no ``key_ref`` value repeats across the ``Keys`` sheet.

    Args:
        keys: The sheet's validated rows.

    Raises:
        DbIntegrityError: If a ``key_ref`` value appears more than once.
    """
    seen: set[str] = set()
    for row in keys:
        key_ref = row.get("key_ref", "")
        if not key_ref:
            continue
        if key_ref in seen:
            raise DbIntegrityError(
                f"Duplicate key_ref in {schema.KEYS_SHEET} sheet: {key_ref!r}",
                sheet=schema.KEYS_SHEET,
                cell=key_ref,
            )
        seen.add(key_ref)


def parse_database(data: bytes, *, source: Path) -> LoadedDatabase:
    """Validate and recompute an ODS database's full contents, from bytes already in hand.

    The side-effect-free half of :func:`load_database`: no file I/O, and
    no known-good refresh. This is what lets a restore validate a backup
    file's bytes *before* they are written anywhere -- calling
    :func:`load_database` directly on a backup path would be wrong for
    that use, since it would refresh the known-good copy for the
    backup's own path rather than the live database's.

    Args:
        data: The full contents of an ``.ods`` file.
        source: Path to name in any error message. Not read -- ``data``
            is used as-is, regardless of what currently sits at this
            path, or whether anything does.

    Returns:
        The fully validated database, with both sheets' rows sorted into
        their canonical order (see :mod:`meshprovision.db.sorting`)
        regardless of the data's own row order. Its ``path`` is
        ``source``.

    Raises:
        SchemaError: If ``data`` is not valid ODF content, is missing
            the ``Nodes`` or ``Keys`` sheet, or either sheet's header
            does not match its schema.
        DbValidationError: If any cell fails validation.
        DuplicateNodeError: If ``Nodes.node_id`` has a duplicate.
        DbIntegrityError: If ``Keys.key_ref`` has a duplicate.
    """
    started = time.monotonic()
    raw = ods_read.read_raw(
        source,
        data=data,
        schema_widths={name: len(spec.columns) for name, spec in schema.SHEET_SPECS.items()},
        header_width=schema_width_for_header,
    )
    for sheet_name in schema.SHEET_NAMES:
        if sheet_name not in raw.sheets:
            raise SchemaError(
                f"{source} is missing the required {sheet_name!r} sheet", sheet=sheet_name
            )
    _check_headers(raw)

    warnings: list[IntegrityWarning] = []
    nodes = _load_sheet_rows(raw.sheets[schema.NODES_SHEET], schema.NODES_SHEET_SPEC, warnings)
    keys = _load_sheet_rows(raw.sheets[schema.KEYS_SHEET], schema.KEYS_SHEET_SPEC, warnings)
    for extra in _extra_content_warnings(raw):
        warnings.append(extra)
        _logger.warning("%s", extra.message())

    # Sorted after warnings are collected (they cite the original ods_row
    # numbers) but before the uniqueness checks below, which don't care
    # about order -- see meshprovision.db.sorting.
    nodes = sorting.sorted_rows(schema.NODES_SHEET, nodes)
    keys = sorting.sorted_rows(schema.KEYS_SHEET, keys)

    _check_unique_node_ids(nodes)
    _check_unique_key_refs(keys)

    _logger.debug(
        "Parsed %s in %.2fs: %d node(s), %d key(s), %d warning(s).",
        source,
        time.monotonic() - started,
        len(nodes),
        len(keys),
        len(warnings),
    )
    return LoadedDatabase(path=source, nodes=nodes, keys=keys, warnings=tuple(warnings))


def database_not_found(path: Path) -> SchemaError:
    """Build the error for a node database that does not exist.

    One wording for every command: the ones that open the database through
    the CLI session and the read-only reports (``mesh status``, ``mesh
    health``, ``mesh network``) that load it directly.

    Args:
        path: The database path, as configured.

    Returns:
        The error to raise, with a ``mesh init`` hint.
    """
    return SchemaError(
        f"Node database not found: {path}",
        hint=(
            f"Run `mesh init` to create an empty database at {path}, or point "
            "--db-path or MESHPROVISION_DB_PATH at your database."
        ),
    )


def database_file_present(path: Path) -> bool:
    """Report whether the node database file exists, refusing what cannot be one.

    Unlike :meth:`Path.is_file`, a directory or special file at ``path``,
    or a parent the user cannot search, is reported as such, rather than
    as "not found, run mesh init" or a bare :class:`PermissionError`.

    Args:
        path: The database path, as configured.

    Returns:
        ``True`` for a regular file; ``False`` when nothing is there.

    Raises:
        DbReadError: If ``path`` is a directory or another thing that is
            not a regular file (a FIFO, a device), or cannot be examined for
            any reason other than being absent.
    """
    try:
        mode = path.stat().st_mode
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError as exc:
        raise DbReadError(f"Could not read the node database {path}: {exc}") from exc
    if stat.S_ISDIR(mode):
        raise DbReadError(
            f"Node database path is a directory, not a file: {path}",
            hint="Point --db-path or MESHPROVISION_DB_PATH at the .ods file itself.",
        )
    if not stat.S_ISREG(mode):
        raise ods_read.not_a_regular_file(path)
    return True


def _read_and_parse(path: Path) -> tuple[LoadedDatabase, bytes, os.stat_result]:
    """Read and validate an ODS database, handing back the raw bytes/stat too.

    The shared read-then-validate step behind both :func:`load_database`
    and :meth:`OdsDatabase.load`: each needs the exact bytes read (and
    their stat) for its own purposes afterwards -- a known-good refresh
    for the former, this session's on-disk-identity bookkeeping for the
    latter -- so this reads the file exactly once and lets each caller
    do its own thing with the result, rather than either re-reading
    ``path`` a second time.

    Args:
        path: Path to the ``.ods`` file.

    Returns:
        The fully validated database, the exact bytes it was parsed
        from, and their ``fstat`` result at read time (see
        :func:`meshprovision.db.ods_read.read_db_file`).

    Raises:
        DbReadError: If the file cannot be opened or read (permissions, I/O).
        SchemaError: If the file is not valid ODF content, is missing
            the ``Nodes`` or ``Keys`` sheet, or either sheet's header
            does not match its schema.
        DbValidationError: If any cell fails validation.
        DuplicateNodeError: If ``Nodes.node_id`` has a duplicate.
        DbIntegrityError: If ``Keys.key_ref`` has a duplicate.
    """
    data, stat_result = ods_read.read_db_file(path)
    loaded = parse_database(data, source=path)
    return loaded, data, stat_result


def load_database(path: Path) -> LoadedDatabase:
    """Read, validate, and recompute an ODS database's full contents.

    Args:
        path: Path to the ``.ods`` file.

    Returns:
        The fully validated database, with both sheets' rows sorted into
        their canonical order (see :mod:`meshprovision.db.sorting`)
        regardless of the file's own row order.

    Raises:
        DbReadError: If the file cannot be opened or read (permissions, I/O).
        SchemaError: If the file is not valid ODF content, is missing
            the ``Nodes`` or ``Keys`` sheet, or either sheet's header
            does not match its schema.
        DbValidationError: If any cell fails validation.
        DuplicateNodeError: If ``Nodes.node_id`` has a duplicate.
        DbIntegrityError: If ``Keys.key_ref`` has a duplicate.

    On success, also best-effort refreshes the file's known-good safety
    copy (see :func:`meshprovision.db.known_good.refresh_known_good`)
    -- every successful load, not just a write, since a load having
    reached this point is itself proof the file is currently valid. The
    copy is written from the exact bytes read and validated here, via
    :func:`meshprovision.db.ods_read.read_db_file`, never by re-opening
    ``path`` afterwards -- so a write landing between validation and the
    refresh can never publish unvalidated content as "known-good". Nor
    does a load that took no lock revert a copy a concurrent ``save()``
    already refreshed while this load was still validating: the refresh
    leaves a copy that already reflects a newer write in place. Never
    fails the load: a refresh failure (full disk, read-only backup
    directory) is logged and swallowed, not raised.
    """
    loaded, data, stat_result = _read_and_parse(path)
    refresh_known_good(path, content=data, source_stat=stat_result)
    return loaded


class OdsDatabase:
    """A read/modify/write session over one ODS file.

    Untyped at this layer: every row is a plain ``dict[str, str]`` keyed
    by column name. db-facade wraps this class with typed repositories.
    ``nodes.py`` and ``keys.py`` both wrap the *same* :class:`OdsDatabase`
    instance so that a single :meth:`save` call writes both sheets
    atomically, in one file, in one backup.

    Concurrency safety is opt-in via :meth:`lock`. A read-only session
    never needs it: every write replaces ``path`` with a single
    ``os.replace()`` (see :mod:`meshprovision.db.atomic_writer`), so a
    reader's :meth:`load` always sees a complete pre- or post-write file,
    never a torn one. A session that may run concurrently with another
    ``mesh`` process holding a write intent must call :meth:`lock`
    *before* :meth:`load` and hold it through :meth:`save` -- see
    :meth:`lock` and :meth:`save` for why the span matters.

    Independently of :meth:`lock`, :meth:`save` also refuses to overwrite
    a file that changed on disk since this session last read or wrote it
    (see :meth:`save`) -- this catches an editor that does not honor
    ``flock`` at all, such as LibreOffice Calc with the file open, which
    :meth:`lock` cannot protect against.
    """

    def __init__(
        self, path: Path, *, backup_dir: Path | None = None, retention: int = DEFAULT_RETENTION
    ) -> None:
        """Initialize a session over ``path``, without reading it yet.

        Args:
            path: Path to the ``.ods`` file.
            backup_dir: Directory to store backups under on :meth:`save`.
            retention: Number of backups to retain on :meth:`save`.
        """
        self._path = path
        self._backup_dir = backup_dir
        self._retention = retention
        self._loaded = False
        self._is_dirty = False
        self._warnings: tuple[IntegrityWarning, ...] = ()
        self._rows: dict[str, tuple[Mapping[str, str], ...]] = {}
        self._lock_cm: contextlib.AbstractContextManager[None] | None = None
        self._disk_identity: tuple[int, int, int, int] | None = None
        self._disk_sha256: str | None = None

    @property
    def path(self) -> Path:
        """Path to the ``.ods`` file this session manages.

        Returns:
            The path passed to the constructor.
        """
        return self._path

    @property
    def loaded(self) -> bool:
        """Whether :meth:`load` has populated this session's rows.

        Returns:
            ``True`` once at least one successful load has completed.
        """
        return self._loaded

    @property
    def warnings(self) -> tuple[IntegrityWarning, ...]:
        """Integrity warnings collected by the most recent load.

        Returns:
            The warnings from the last :meth:`load` call.
        """
        return self._warnings

    def lock(self, *, timeout: float | None = None) -> None:
        """Acquire the cross-process write lock for this database.

        Must be called before :meth:`load` -- locking after the read
        would leave a window in which another process's write lands
        between the two, reintroducing the stale-snapshot race this
        exists to close. A no-op if already held by this session.

        Args:
            timeout: Seconds to poll before giving up. ``None`` (the
                default) defers to :func:`meshprovision.db.locking.
                exclusive_lock`'s own resolution (an explicit argument,
                then the ``MESHPROVISION_LOCK_TIMEOUT`` environment
                variable, then
                :data:`~meshprovision.db.locking.DEFAULT_LOCK_TIMEOUT`).

        Raises:
            DatabaseLockedError: If another process holds the lock and
                does not release it within the resolved timeout.
            AtomicWriteError: If the sidecar lock file itself cannot be
                created or acquired.
            SettingsError: If ``MESHPROVISION_LOCK_TIMEOUT`` is set to a
                malformed value.
        """
        if self._lock_cm is not None:
            return
        cm = locking.exclusive_lock(self._path, timeout=timeout)
        cm.__enter__()
        self._lock_cm = cm

    def unlock(self) -> None:
        """Release the cross-process write lock. Idempotent.

        A no-op when the lock is not currently held by this session.
        """
        if self._lock_cm is None:
            return
        cm = self._lock_cm
        self._lock_cm = None
        cm.__exit__(None, None, None)

    def __enter__(self) -> OdsDatabase:
        """Enter as a context manager, unlocking on exit.

        Returns:
            This instance.
        """
        return self

    def __exit__(self, *exc_info: object) -> None:
        """Release the write lock, if held. Delegates to :meth:`unlock`.

        Args:
            *exc_info: The exception triple, unused -- the lock is
                released the same way whether the block raised or not.
        """
        self.unlock()

    def load(self, *, force: bool = False, refresh_copy: bool = True) -> None:
        """Load the database from disk, unless already loaded.

        Also records this read's on-disk identity (device/inode/mtime/
        size) and content hash, which :meth:`save` later compares the
        file against to detect a concurrent external edit -- see
        :meth:`save`.

        Args:
            force: When true, reload even if already loaded, discarding
                any unsaved in-memory changes.
            refresh_copy: Whether to refresh the known-good safety copy; false
                for a command that writes no file at all.

        Raises:
            DbReadError: If the file cannot be opened or read (permissions, I/O).
            SchemaError: If the file does not exist (:func:`database_not_found`),
                is not valid ODF content or does not match its schema.
            DbValidationError: If any cell fails validation.
            DuplicateNodeError: If ``Nodes.node_id`` has a duplicate.
            DbIntegrityError: If ``Keys.key_ref`` has a duplicate.
        """
        if self._loaded and not force:
            return
        try:
            loaded, data, stat_result = _read_and_parse(self._path)
        except DbReadError as exc:
            if isinstance(exc.__cause__, FileNotFoundError):
                raise database_not_found(self._path) from exc
            raise
        # Calls refresh_known_good itself, rather than going through
        # load_database(), so the file is read exactly once per load --
        # load_database()'s own public signature returns only a
        # LoadedDatabase, with no way to also hand back the bytes/stat
        # this session needs for its own identity bookkeeping below.
        if refresh_copy:
            refresh_known_good(self._path, content=data, source_stat=stat_result)
        self._rows = {schema.NODES_SHEET: loaded.nodes, schema.KEYS_SHEET: loaded.keys}
        self._warnings = loaded.warnings
        self._loaded = True
        self._is_dirty = False
        self._disk_identity = (
            stat_result.st_dev,
            stat_result.st_ino,
            stat_result.st_mtime_ns,
            stat_result.st_size,
        )
        self._disk_sha256 = hashlib.sha256(data).hexdigest()

    def rows(self, sheet: str) -> tuple[Mapping[str, str], ...]:
        """Return one sheet's current in-memory rows, loading first if needed.

        Args:
            sheet: The sheet name (``"Nodes"`` or ``"Keys"``).

        Returns:
            The sheet's rows.

        Raises:
            SchemaError: If ``sheet`` is not a known sheet name.
        """
        self.load()
        if sheet not in self._rows:
            raise SchemaError(f"Unknown sheet: {sheet!r}", sheet=sheet)
        return self._rows[sheet]

    def replace(self, sheet: str, rows: Sequence[Mapping[str, str]]) -> None:
        """Replace one sheet's in-memory rows. Does not touch disk.

        The stored rows are sorted into their canonical order (see
        :mod:`meshprovision.db.sorting`) regardless of the order passed
        in, so a subsequent :meth:`rows` call -- and thus ``mesh db
        list``/``mesh status`` -- reflects the new order immediately,
        within the same session, without waiting for a save/reload.

        Args:
            sheet: The sheet name (``"Nodes"`` or ``"Keys"``).
            rows: The new full set of rows for ``sheet``.

        Raises:
            SchemaError: If ``sheet`` is not a known sheet name.
        """
        self.load()
        if sheet not in schema.SHEET_SPECS:
            raise SchemaError(f"Unknown sheet: {sheet!r}", sheet=sheet)
        self._rows[sheet] = sorting.sorted_rows(sheet, tuple(dict(row) for row in rows))
        self._is_dirty = True

    def dirty(self) -> bool:
        """Whether there are in-memory changes not yet written to disk.

        Returns:
            ``True`` if :meth:`replace` has been called since the last
            load or save.
        """
        return self._is_dirty

    def extra_content_places(self) -> tuple[str, ...]:
        """Name every place the last load found content a save would delete.

        Returns:
            One ``"<cell> (<detail>)"`` entry per sheet holding such content
            (an :attr:`IntegrityWarningKind.EXTRA_CONTENT` warning), in load
            order; empty when there is none.
        """
        return tuple(
            f"{w.cell} ({w.detail})"
            for w in self._warnings
            if w.kind == IntegrityWarningKind.EXTRA_CONTENT
        )

    def refuse_if_save_would_delete_content(self) -> None:
        """Refuse a write session over a file a save would lose content from.

        :meth:`save` rebuilds the file from the ``Nodes`` and ``Keys``
        columns alone, so everything else the load found (an
        :attr:`IntegrityWarningKind.EXTRA_CONTENT` warning) would be
        deleted. A write command calls this right after loading, before it
        does anything else -- never at :meth:`save`, which ``mesh
        provision`` reaches only after it has written a device. A command
        run with ``--discard-extra-content`` skips this call instead (see
        :mod:`meshprovision.cli.db_discard`).

        Raises:
            DbIntegrityError: If the last load found such content, naming
                every place it sits.
        """
        extra = [w for w in self._warnings if w.kind == IntegrityWarningKind.EXTRA_CONTENT]
        if not extra:
            return
        raise DbIntegrityError(
            f"{self._path} holds content mesh does not keep: "
            f"{'; '.join(self.extra_content_places())}. Saving would delete it, so nothing "
            "was changed.",
            sheet=extra[0].sheet,
            cell=extra[0].cell,
            hint=(
                "Move what you want to keep into the Nodes sheet's notes column or another "
                "file, delete the rest in LibreOffice, save, and re-run. Or re-run with "
                "--discard-extra-content: the save then deletes all of it, after a backup of "
                "the file as it is now. Read-only commands (`mesh status`, `mesh db list`, "
                "`mesh db verify`) still work meanwhile."
            ),
        )

    def _raise_concurrent_modification(self) -> NoReturn:
        """Raise :class:`DbConcurrentModificationError` for :attr:`_path`.

        Raises:
            DbConcurrentModificationError: Always.
        """
        raise DbConcurrentModificationError(
            f"{self._path} changed on disk after mesh read it; nothing was written.",
            path=str(self._path),
            hint="Close/save it in LibreOffice, then re-run; your edit was kept.",
        )

    def _check_not_concurrently_modified(self) -> None:
        """Refuse to proceed if the on-disk file no longer matches this session's own view.

        Compares device/inode/mtime/size first -- cheap, and narrows the
        race window to the time between this check and the write that
        follows it down to milliseconds, though it can never close that
        window entirely, since a concurrent writer (LibreOffice's own
        save ignores ``flock`` entirely) is not itself blocked by this
        check. A mismatch there alone is not necessarily a real edit --
        a bare ``touch``, or some external tool that rewrites the file
        in place via its own temp-then-rename (new inode, same bytes) --
        so only a mismatch that *also* disagrees by content hash is
        treated as a genuine concurrent modification.

        Raises:
            DbConcurrentModificationError: If the file changed (or is no
                longer readable) since this session's own last load or
                save.
        """
        try:
            stat_result = self._path.stat()
        except OSError:
            self._raise_concurrent_modification()
        current_identity = (
            stat_result.st_dev,
            stat_result.st_ino,
            stat_result.st_mtime_ns,
            stat_result.st_size,
        )
        if current_identity == self._disk_identity:
            return
        try:
            current_bytes = self._path.read_bytes()
        except OSError:
            self._raise_concurrent_modification()
        if hashlib.sha256(current_bytes).hexdigest() != self._disk_sha256:
            self._raise_concurrent_modification()

    def save(self) -> None:
        """Back up the current file, then write both sheets to disk atomically.

        A no-op when not dirty.

        Does **not** acquire the write lock itself -- a caller that may
        run concurrently with another ``mesh`` process must hold it
        across the whole load-modify-save cycle via :meth:`lock`, not
        just around this call: re-acquiring only here would leave this
        session's in-memory state stale relative to a write that landed
        after :meth:`load` but before :meth:`lock`, and locking again
        while already held would need re-entrancy bookkeeping this class
        does not have. :meth:`~meshprovision.cli.common.CliContext.
        open_database` does this for you.

        Before writing, also refuses (see
        :meth:`_check_not_concurrently_modified`) if the file on disk no
        longer matches what this session's own last :meth:`load` or
        :meth:`save` observed -- an editor that does not honor the write
        lock at all, most notably LibreOffice Calc with the file open
        (its own flock is advisory and LibreOffice ignores it), can still
        save over this session's changes between its :meth:`load` and
        this call. This check only narrows that race window to
        milliseconds; it does not close it. A second :meth:`save` within
        the same session (after this session's own first save updated
        its recorded identity below) is never refused by its own prior
        write.

        Raises:
            DbConcurrentModificationError: If the file changed on disk
                since this session last observed it. A subclass of
                :class:`AtomicWriteError`.
            AtomicWriteError: If the write or backup fails, or the
                serialized document does not load back (nothing is
                backed up or written then; see below).

        The serialized bytes are validated via :func:`parse_database`
        before anything touches disk, so a document that would not load
        (a cell odfpy cannot serialize, a duplicate node id) never
        replaces the good file. On success, also best-effort refreshes
        the file's known-good safety copy (see
        :func:`meshprovision.db.known_good.refresh_known_good`) from
        exactly those bytes -- mirroring what :func:`load_database`
        already does for a successful read, so the copy no longer goes
        stale between a write and whatever load happens to run next. A
        refresh failure is logged as a warning, never raised -- the
        write itself already succeeded and must not be rolled back over
        a safety-copy problem.
        """
        if not self._is_dirty:
            _logger.debug("save() called on a clean database; nothing to write.")
            return
        if self._disk_identity is not None:
            self._check_not_concurrently_modified()
        started = time.monotonic()
        written = ods_write.write_database(
            self._path,
            nodes=self._rows.get(schema.NODES_SHEET, ()),
            keys=self._rows.get(schema.KEYS_SHEET, ()),
            backup=True,
            backup_dir=self._backup_dir,
            retention=self._retention,
            check=self._check_loads,
        )
        self._is_dirty = False
        self._disk_identity = (
            written.stat.st_dev,
            written.stat.st_ino,
            written.stat.st_mtime_ns,
            written.stat.st_size,
        )
        self._disk_sha256 = hashlib.sha256(written.data).hexdigest()
        _logger.debug(
            "Saved %s in %.2fs: %d node(s), %d key(s).",
            self._path,
            time.monotonic() - started,
            len(self._rows.get(schema.NODES_SHEET, ())),
            len(self._rows.get(schema.KEYS_SHEET, ())),
        )
        # Best-effort: refresh the known-good copy from the bytes just
        # written (already validated by _check_loads), exactly as
        # load_database() does for a read, so the copy does not go stale
        # until the next load happens to run (see the module-level
        # discussion in load_database()). Reuses written.stat/written.data
        # rather than re-stat'ing self._path -- stat'ing again here could
        # pick up a concurrent writer's identity instead of the bytes this
        # save() actually wrote, the same TOCTOU load_database() avoids on
        # the read side.
        try:
            refresh_known_good(self._path, content=written.data, source_stat=written.stat)
        except MeshprovisionError as exc:
            _logger.warning(
                "Wrote %s but could not refresh its known-good copy: %s",
                self._path,
                exc,
            )

    def _check_loads(self, data: bytes) -> None:
        """Refuse to write a serialized document that would not load back.

        Args:
            data: The serialized ``.ods`` bytes about to be written.

        Raises:
            AtomicWriteError: If :func:`parse_database` rejects ``data``;
                nothing has been backed up or written yet.
        """
        try:
            parse_database(data, source=self._path)
        except MeshprovisionError as exc:
            raise AtomicWriteError(
                f"{self._path} was not written: the new content would not load back ({exc})",
                path=str(self._path),
                hint="The database file is unchanged; please report this as a bug.",
            ) from exc

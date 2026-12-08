"""Human-readable diagnosis for a mismatched ODS header row.

Split out of :mod:`meshprovision.db.ods` (already 1200+ lines) since this
is pure text formatting with no ODF/odfpy dependency: given the header
row actually found in a sheet and the column names
:mod:`meshprovision.db.schema` expects there, render an aligned
``cell``/``expected``/``found`` table plus a best-guess diagnosis of what
happened to the file -- a column deleted, inserted, renamed, or the
whole row reordered -- instead of a bare "expected (...), found (...)"
line dumping two raw Python tuples (which, for a 23-column sheet, can run
past a terminal's scrollback in one unreadable paragraph).

A cell that is not a column name may be a data value (a data row pasted
or shifted into row 1), so one that looks like secret material -- four
or more digits such as a BLE PIN however it is spaced, hex bytes, or a
long base64 or hex token such as a key -- is never echoed, in the table
or the hint, wherever it sits; only its length is shown.
"""

from __future__ import annotations

import difflib
import itertools
import re
from collections.abc import Sequence
from typing import Final

from meshprovision.db.schema import column_letter

__all__ = ["describe_header_mismatch"]

_MAX_CELL_DISPLAY: Final[int] = 60
"""Cap on how much of one cell's text is echoed into the diagnosis table.

A stray hand-edit can put arbitrarily long text in a header cell (see
the LibreOffice-comment-leak bug this module's caller was written to
diagnose); without a cap, one such cell reproduces the exact
wall-of-text problem this module exists to avoid.
"""

_MIN_SECRET_DIGITS: Final[int] = 4
"""A cell with this many digits in all may be a BLE PIN (six digits), however
written: ``123456``, ``123456.0``, ``123 456``, ``123-456``."""

_HEX_BYTE_RUN: Final[re.Pattern[str]] = re.compile(
    r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{2}(?:[\s:.-]+[0-9A-Fa-f]{2}){3,}(?![0-9A-Fa-f])"
)
"""Four or more hex bytes apart (``de ad be ef``, ``DE:AD:BE:EF``): key material."""

_KEY_TOKEN: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9+/=_-]{16,}")
"""A long token of base64 (or hex) characters: a key, or a list of keys."""

_NAME_TOKEN: Final[re.Pattern[str]] = re.compile(r"[a-z_]+")
"""A lowercase snake_case word, the shape of every column name: never a key."""

_TOKEN_SEPARATORS: Final[re.Pattern[str]] = re.compile(r"[\s,;]+")

_ROLLBACK_HINT: Final[str] = (
    "Roll back if this wasn't intentional: `mesh db backup --list`, then "
    "`mesh db restore <backup>`."
)


def _truncate(value: str) -> str:
    """Shorten ``value`` to :data:`_MAX_CELL_DISPLAY` characters, marked with an ellipsis."""
    if len(value) <= _MAX_CELL_DISPLAY:
        return value
    return value[: _MAX_CELL_DISPLAY - 1] + "…"


def _looks_secret(value: str) -> bool:
    """Tell whether a cell's text could be a secret column's value.

    Args:
        value: The cell's text.

    Returns:
        ``True`` when it holds at least :data:`_MIN_SECRET_DIGITS` digits
        in all, or a run of four hex bytes apart, or any of its words
        (split at whitespace, commas and semicolons) is a run of at least
        16 base64 or hex characters that is not a lowercase snake_case
        word. No column name is any of these.
    """
    if sum(char.isdigit() for char in value) >= _MIN_SECRET_DIGITS:
        return True
    if _HEX_BYTE_RUN.search(value):
        return True
    return any(
        _KEY_TOKEN.fullmatch(token) and not _NAME_TOKEN.fullmatch(token)
        for token in _TOKEN_SEPARATORS.split(value)
    )


def _show(value: str) -> str:
    """Render a found cell for the table: truncated, or hidden when it may be a secret.

    Every column name is a lowercase snake_case word, so it is always shown.

    Args:
        value: The cell's text.

    Returns:
        ``value`` (see :func:`_truncate`), or, when it looks secret
        (:func:`_looks_secret`), a placeholder giving only its length.
    """
    return _hidden(value) if _looks_secret(value) else _truncate(value)


def _hidden(value: str) -> str:
    """Render a hidden cell: only its length."""
    return f"(hidden, {len(value)} characters: may be a secret value)"


def _cell_ref(index: int) -> str:
    """Render a 0-based column index as a header-row cell reference (``"E1"``)."""
    return f"{column_letter(index)}1"


def _render_table(found: Sequence[str], expected: Sequence[str]) -> list[str]:
    """Render the aligned ``cell``/``expected``/``found`` diagnosis table.

    Built from :class:`difflib.SequenceMatcher` opcodes over
    ``(found, expected)``: a run of matching columns collapses to one
    ``"A1-D1  (4 columns match)"`` line, and every other opcode
    (``replace``/``delete``/``insert``) expands to one table row per
    column touched, padding the shorter side with a placeholder so an
    inserted or deleted column still lines up against a real cell
    reference.

    Args:
        found: The header row actually read from the file.
        expected: The column names the schema expects, in order.

    Returns:
        The table's lines, including its own header row.
    """
    lines = ["  cell    expected             found in file"]
    matcher = difflib.SequenceMatcher(None, found, expected, autojunk=False)
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            count = i2 - i1
            ref = _cell_ref(i1) if count == 1 else f"{_cell_ref(i1)}-{_cell_ref(i2 - 1)}"
            noun, verb = ("column", "matches") if count == 1 else ("columns", "match")
            lines.append(f"  {ref:<7} ({count} {noun} {verb})")
            continue
        for offset, (found_name, expected_name) in enumerate(
            itertools.zip_longest(found[i1:i2], expected[j1:j2])
        ):
            found_display = _show(found_name) if found_name is not None else "(no cell)"
            expected_display = (
                _truncate(expected_name) if expected_name is not None else "(no column)"
            )
            lines.append(f"  {_cell_ref(i1 + offset):<7} {expected_display:<20} {found_display}")
    return lines


def _quoted(value: str) -> str:
    """Render a found cell for the hint: quoted, or hidden as in the table (see :func:`_show`)."""
    return _hidden(value) if _looks_secret(value) else repr(value)


def _diagnose(found: Sequence[str], expected: Sequence[str]) -> str:
    """Guess what edit produced this mismatch, from the shape of the difference.

    Checked in order: a prefix match (columns added to the schema since
    this file was written -- the common "regenerate and re-apply"
    upgrade case), the same names present but reordered, then a single
    isolated deleted/inserted/renamed column. Anything else -- multiple
    simultaneous changes, or a header that shares no structure with the
    schema at all -- gets a generic fallback rather than a guess likely
    to be wrong.

    Args:
        found: The header row actually read from the file.
        expected: The column names the schema expects, in order.

    Returns:
        A one-or-two-sentence diagnosis, always ending with the
        rollback instructions.
    """
    if len(found) < len(expected) and tuple(expected[: len(found)]) == tuple(found):
        missing = expected[len(found) :]
        diagnosis = (
            f"Missing trailing column(s): {tuple(missing)!r}. If this file predates a "
            f"schema update, add the missing header cell(s) by hand, in that order: "
            f"`mesh --db-path new.ods init --yes` writes an empty database with the "
            f"current column layout to copy them from."
        )
        return f"{diagnosis} {_ROLLBACK_HINT}"

    if sorted(found) == sorted(expected) and tuple(found) != tuple(expected):
        return f"The columns are all present but in the wrong order. {_ROLLBACK_HINT}"

    matcher = difflib.SequenceMatcher(None, found, expected, autojunk=False)
    changes = [op for op in matcher.get_opcodes() if op[0] != "equal"]
    if len(changes) == 1:
        tag, i1, i2, j1, j2 = changes[0]
        if tag == "insert" and j2 - j1 == 1:
            diagnosis = (
                f"Column {expected[j1]!r} looks deleted -- every later column shifted "
                f"left by one. Re-insert it at {_cell_ref(i1)}."
            )
            return f"{diagnosis} {_ROLLBACK_HINT}"
        if tag == "delete" and i2 - i1 == 1:
            diagnosis = (
                f"An extra column ({_quoted(found[i1])}) looks inserted at {_cell_ref(i1)} -- "
                f"every later column shifted right by one. Remove it, moving anything you "
                f"need into the notes column: a save keeps only mesh's own columns."
            )
            return f"{diagnosis} {_ROLLBACK_HINT}"
        if tag == "replace" and i2 - i1 == 1 and j2 - j1 == 1:
            diagnosis = (
                f"Column {_cell_ref(i1)} looks renamed: expected {expected[j1]!r}, "
                f"found {_quoted(found[i1])}."
            )
            return f"{diagnosis} {_ROLLBACK_HINT}"

    return (
        f"The header doesn't match any of the usual edit patterns (a single deleted, "
        f"inserted, or renamed column, or the columns reordered). {_ROLLBACK_HINT}"
    )


def describe_header_mismatch(
    *, sheet: str, found: Sequence[str], expected: Sequence[str]
) -> tuple[str, str]:
    """Render a human-readable diagnosis of one sheet's mismatched header row.

    Args:
        sheet: The sheet's name, for the message's opening line.
        found: The header row actually read from the file. The caller is
            responsible for trimming trailing blank cells first --
            distinguishing "no cell" from "cell holds an empty string"
            is the caller's job, not this formatter's.
        expected: The column names :mod:`meshprovision.db.schema`
            expects, in order.

    Returns:
        A ``(message, hint)`` pair: ``message`` is the full aligned-table
        description, suitable as a
        :class:`~meshprovision.errors.SchemaError`'s main text; ``hint``
        is the best-guess diagnosis plus rollback instructions.
    """
    lines = [
        f"{sheet} sheet: the header row (row 1) does not match the expected layout.",
        "",
        *_render_table(found, expected),
        "",
        f"  {len(expected)} column(s) expected, {len(found)} found.",
    ]
    return "\n".join(lines), _diagnose(found, expected)

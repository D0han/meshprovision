"""Defensive extraction of one ODS cell's content, shared by the reader and the content scan.

Split out of :mod:`meshprovision.db.ods_read` for size: :mod:`meshprovision.db.ods_read`
reads rows with these helpers, and :mod:`meshprovision.db.content_scan` uses the same
ones to decide whether a cell holds anything a save would drop. Every cell is read as
an explicit string, never trusting odfpy's own typing -- see :func:`extract_cell`.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any, Final

from odf import table as odf_table
from odf import teletype
from odf import text as odf_text
from odf.element import Node

__all__ = [
    "COVERED_CELL_QNAME",
    "MAX_REPEAT",
    "TABLE_CELL_QNAME",
    "CellValue",
    "cell_own_text",
    "extract_cell",
    "int_attr",
    "is_element",
]

TABLE_CELL_QNAME: Final[tuple[str, str]] = (odf_table.TABLENS, "table-cell")
COVERED_CELL_QNAME: Final[tuple[str, str]] = (odf_table.TABLENS, "covered-table-cell")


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
            :func:`cell_own_text`), always populated regardless of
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


def is_element(node: Any) -> bool:
    """Whether an odfpy node is an element (not text or a comment)."""
    return bool(getattr(node, "nodeType", None) == Node.ELEMENT_NODE)


MAX_REPEAT: Final[int] = 1 << 24
"""Upper bound on any repeat count read from a file (16 777 216).

Larger than any sheet LibreOffice or Excel can hold (about a million rows,
16 384 columns), so no real file is affected. A hostile or corrupt file can
claim thousands of digits: unbounded, the counts :mod:`meshprovision.db.content_scan`
multiplies out grow past what Python will turn back into a string, and every
command loading the file would crash instead of warning."""

_MAX_REPEAT_DIGITS: Final[int] = len(str(MAX_REPEAT))


def int_attr(elem: Any, name: str, *, default: int) -> int:
    """Read a repeat-count ODF attribute, tolerating absence/garbage, at most :data:`MAX_REPEAT`.

    Any run of decimal digits (ASCII or another script's, as :meth:`str.isdecimal`
    accepts) is read as a count: leading zeros are dropped first, and a count with
    more digits left than :data:`MAX_REPEAT` has is clamped without being parsed.
    :func:`int` refuses a string of over 4300 digits, leading zeros included, which
    would otherwise turn a huge count into ``default``.

    Args:
        elem: The odfpy element to read from.
        name: The attribute's Python-side (no-hyphen) name.
        default: Value to use when the attribute is absent or unparsable.

    Returns:
        The parsed integer capped at :data:`MAX_REPEAT`, or ``default``.
    """
    raw = elem.getAttribute(name)
    if raw is None:
        return default
    text = str(raw).strip()
    if text.isdecimal():
        digits = "".join(str(unicodedata.decimal(char)) for char in text).lstrip("0")
        if len(digits) > _MAX_REPEAT_DIGITS:
            return MAX_REPEAT
        return min(int(digits or "0"), MAX_REPEAT)
    try:
        return min(int(text), MAX_REPEAT)
    except (TypeError, ValueError):
        return default


_PARAGRAPH_QNAMES: Final[frozenset[tuple[str, str]]] = frozenset(
    {(odf_text.TEXTNS, "p"), (odf_text.TEXTNS, "h")}
)
"""``text:p``/``text:h`` -- the only children of a cell that hold its own text.

A cell can also carry an ``office:annotation`` (a Calc comment) and, once
LibreOffice has touched the file, ``draw:*`` shapes anchoring that
comment's on-screen box. Neither is part of the cell's value, so
:func:`cell_own_text` walks only these direct children instead of
recursing into the whole cell.
"""


def cell_own_text(cell_elem: Any) -> str:
    r"""Extract a cell's own text, ignoring any attached comment.

    ``teletype.extractText`` recurses into *every* descendant, comment
    included -- harmless for a file this project wrote (whose header
    cells carry their column description as an ``office:annotation``,
    see :func:`meshprovision.db.ods_write._build_header_row`) only because
    :func:`extract_cell` prefers the cached ``office:string-value`` and never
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
        if is_element(child) and child.qname in _PARAGRAPH_QNAMES
    ]
    return "\n".join(paragraphs)


def extract_cell(cell_elem: Any) -> CellValue:
    """Defensively extract one ``table:table-cell``'s content.

    Prefers the cached ``office:string-value`` when the cell is
    explicitly typed as a string; otherwise falls back to the cell's own
    extracted paragraph text (see :func:`cell_own_text`), which is what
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
    own_text = cell_own_text(cell_elem)
    text = string_value if value_type == "string" and string_value is not None else own_text
    return CellValue(text=text, formula=formula, value_type=value_type, paragraph_text=own_text)

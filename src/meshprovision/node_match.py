"""Which node of the database the operator may have meant: the closest ids and names.

Commands take a node's id, most of them its short name too. Someone who typed
its long name, only the last digits of its id or an id with a typing error is
told which nodes come close. Nothing
acts on a guess: the text is for the reader, who runs the command again.
Pure: no I/O.
"""

from __future__ import annotations

import difflib
from collections.abc import Iterable
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.nodeid import NodeId

__all__ = ["LIST_HINT", "close_nodes", "close_to_id", "did_you_mean", "missing_node_hint"]

LIST_HINT: Final[str] = "`mesh db list` shows the ids the database has."

_MAX_SHOWN: Final[int] = 3
_CUTOFF: Final[float] = 0.75
"""How alike two texts must be, as :mod:`difflib` counts it: two wrong digits of eight."""

_MIN_SUFFIX: Final[int] = 4
"""How many last digits of an id name a node, as in a factory-default short name."""


def _exact(typed: str, record: NodeRecord) -> bool:
    names = {record.short_name.casefold(), record.long_name.casefold()} - {""}
    is_suffix = len(typed) >= _MIN_SUFFIX and record.node_id.endswith(typed)
    return typed in names or is_suffix


def _likeness(typed: str, record: NodeRecord) -> float:
    texts = (record.node_id, record.short_name.casefold(), record.long_name.casefold())
    return max(difflib.SequenceMatcher(None, typed, text).ratio() for text in texts if text)


def _named(text: str, records: Iterable[NodeRecord]) -> tuple[NodeRecord, ...]:
    return tuple(record for record in records if text and _exact(text, record))


def _similar(text: str, records: Iterable[NodeRecord]) -> tuple[NodeRecord, ...]:
    rated = sorted(
        ((_likeness(text, record), record) for record in records), key=lambda rating: -rating[0]
    )
    return tuple(record for likeness, record in rated if text and likeness >= _CUTOFF)


def close_nodes(typed: str, records: Iterable[NodeRecord]) -> tuple[NodeRecord, ...]:
    """Return the active nodes that ``typed`` may mean, the closest first, at most three.

    Args:
        typed: What was typed where an id belongs, such as a name.
        records: The database's rows.

    Returns:
        The nodes with that name or those last digits; when there is none, the ones
        with a similar name or id.
    """
    text = typed.strip().removeprefix("!").casefold()
    active = [record for record in records if not record.is_archived]
    return (_named(text, active) or _similar(text, active))[:_MAX_SHOWN]


def close_to_id(node: NodeId, records: Iterable[NodeRecord]) -> tuple[NodeRecord, ...]:
    """Return the active nodes that an id without a row may mean, at most three.

    A name such as ``BEEF``, ``be01`` or ``1234`` reads as a short id, so its
    digits are compared the way they were typed, without leading zeros.

    Args:
        node: The id as it was read.
        records: The database's rows.
    """
    active = [record for record in records if not record.is_archived]
    digits = node.hex.lstrip("0")
    found = _named(digits, active) or _named(str(node.num), active) or _similar(digits, active)
    return found[:_MAX_SHOWN]


def did_you_mean(records: Iterable[NodeRecord]) -> str:
    """Return ``Did you mean deadbe01 (Hilltop)?``, or ``""`` for no nodes.

    Args:
        records: The nodes, as :func:`close_nodes` returns them.
    """
    shown = [
        f"{record.node_id} ({name})" if name else record.node_id
        for record in records
        for name in (record.long_name or record.short_name,)
    ]
    if not shown:
        return ""
    return f"Did you mean {shown[0] if len(shown) == 1 else 'one of: ' + ', '.join(shown)}?"


def missing_node_hint(node: NodeId, records: Iterable[NodeRecord], hint: str = LIST_HINT) -> str:
    """Return what to do about an id that has no row: the closest nodes, then ``hint``.

    Args:
        node: The id.
        records: The database's rows.
        hint: What helps whether or not a node comes close.
    """
    return " ".join(filter(None, (did_you_mean(close_to_id(node, records)), hint)))

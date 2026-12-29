"""Move a node's database row to a new node id: the one row-move primitive.

Firmware >= 2.8 derives a node's id from its public key
(:func:`~meshprovision.nodeid.key_derived_id`): a node upgraded from 2.7
renumbers on its first 2.8 boot, and any 2.8 node renumbers after a key
write. Everything this database keys by node id must then follow it.
:func:`renumber_rows` moves, in memory only:

- the ``Nodes`` row, with a note appended to ``notes`` saying which id it
  had until when (see :func:`renumber_note`);
- the node's own ``Keys`` rows (``<id>_pub``, ``<id>_priv``, ``<id>_psk``),
  keeping their material, origin and timestamp;
- every ``authorized_admin_keys`` reference to them, on every row.

:func:`check_renumber` holds the guards ``mesh db renumber`` applies
first. The new id must be the one firmware derives from a key this node
is known to hold, its recorded public key (held by no other node row) or
the pending keypair an interrupted ``mesh provision`` left for it, unless
the operator forces it; whatever is forced, the old row must exist and not
be archived, and the new id must be free (no row, no key rows) and not
reserved.

The pending-keypair file, the region memo and the health history live
outside the database and are moved by the caller after the save.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Final, NoReturn

from meshprovision.db.keys import KeyRecord, KeyRepository
from meshprovision.db.nodes import NodeRepository
from meshprovision.db.schema import KeyType, is_canonical_node_owner, ref_for
from meshprovision.errors import ARCHIVED_NODE_HINT, NodeNotFoundError, RenumberRefusedError
from meshprovision.node_match import missing_node_hint
from meshprovision.nodeid import NodeId, is_reserved_id, key_derived_id

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "NOTE_SEPARATOR",
    "DerivedId",
    "IdSource",
    "Renumbered",
    "append_note",
    "check_new_id",
    "check_renumber",
    "derive_new_id",
    "former_ids",
    "is_derived_id",
    "renumber_note",
    "renumber_rows",
]

NOTE_SEPARATOR: Final[str] = "; "
"""Joins a note appended to a non-empty ``notes`` cell."""

_ARCHIVED_NEW_HINT: Final[str] = (
    "An archived row is kept for its audit history, and no command removes it. If "
    "{old}'s device now reports {new} and that row is no longer needed, delete it (and any "
    "of its key rows on the Keys sheet) by hand, run `mesh db verify`, then renumber again."
)
"""The way out when the id a node came back under is an archived row's."""

_NOT_FOUND_HINT: Final[str] = (
    "Name the id the database has: `mesh db list`; `mesh db renumber` lists the nodes "
    "that came back under a new id."
)
"""For an OLD with no row: often the new id, or a node already renumbered."""

_FORCE_HINT: Final[str] = (
    "Check that the device now reporting {new} really is {old} (the same hardware), "
    "then re-run with --force to move it anyway."
)


@dataclass(frozen=True, slots=True)
class Renumbered:
    """What :func:`renumber_rows` moved.

    Attributes:
        old: The id the row had.
        new: The id it has now.
        keys: The node's ``Keys`` references under the new id, in
            ``KeyType`` order.
        referencing: The other rows whose ``authorized_admin_keys`` were
            rewritten, by hex id (the moved row's own are rewritten as it
            moves).
        note: The note appended to the row's ``notes``.
    """

    old: NodeId
    new: NodeId
    keys: tuple[str, ...]
    referencing: tuple[str, ...]
    note: str


def renumber_note(old: NodeId, *, until: datetime, derived: bool = True) -> str:
    """Say which id a node had until when, for its ``notes`` cell.

    Args:
        old: The id the node had.
        until: When it stopped having it (the UTC date is used).
        derived: Whether its new id is known to derive from its key.

    Returns:
        For example ``"node id was !deadbe01 until 2026-11-01 (firmware
        2.8 key-derived id)"``; ``(moved by hand with --force)`` for an id
        not ``derived``.
    """
    day = until.astimezone(UTC).strftime("%Y-%m-%d")
    why = "firmware 2.8 key-derived id" if derived else "moved by hand with --force"
    return f"node id was {old.display} until {day} ({why})"


_FORMER_ID_RE: Final[re.Pattern[str]] = re.compile(
    r"\bnode id was !([0-9a-f]{8}) until (\d{4}-\d{2}-\d{2})\b"
)
"""How a :func:`renumber_note` reads in a ``notes`` cell."""


def former_ids(notes: str) -> dict[str, str]:
    """Read the ids a node had from the renumber notes in its ``notes`` cell.

    Args:
        notes: The cell's text.

    Returns:
        Each former hex id, with the last UTC day it was the node's
        (``YYYY-MM-DD``).
    """
    former: dict[str, str] = {}
    for node, day in _FORMER_ID_RE.findall(notes):
        former[node] = max(day, former.get(node, day))
    return former


def append_note(notes: str, note: str) -> str:
    """Append ``note`` to a ``notes`` cell, after :data:`NOTE_SEPARATOR` when not empty.

    Args:
        notes: The cell's current text.
        note: The note to add.

    Returns:
        The new cell text.
    """
    return f"{notes}{NOTE_SEPARATOR}{note}" if notes else note


def _own_refs(node: NodeId) -> tuple[str, ...]:
    """Return a node's own ``Keys`` references, in ``KeyType`` order."""
    return tuple(ref_for(node.hex, key_type) for key_type in KeyType)


def _refuse(message: str, *, old: NodeId, new: NodeId | None, hint: str | None = None) -> NoReturn:
    """Raise :class:`RenumberRefusedError` for ``old`` -> ``new`` (``""`` when not known)."""
    raise RenumberRefusedError(
        message, old=old.display, new="" if new is None else new.display, hint=hint
    )


def _check_not_archived(nodes: NodeRepository, *, old: NodeId, new: NodeId | None) -> None:
    """Refuse an archived ``old`` row; raise :class:`NodeNotFoundError` for a missing one."""
    record = nodes.find(old)
    if record is None:
        raise NodeNotFoundError(
            f"Node {old.display} not found in database",
            node_id=old.hex,
            source="database",
            hint=missing_node_hint(old, nodes.all(), _NOT_FOUND_HINT),
        )
    if record.is_archived:
        _refuse(
            f"Node {old.display} was archived via `mesh db forget`.",
            old=old,
            new=new,
            hint=ARCHIVED_NODE_HINT,
        )


class IdSource(StrEnum):
    """Which key :func:`derive_new_id` derived the new id from."""

    RECORDED_KEY = "recorded-key"
    PENDING_KEYPAIR = "pending-keypair"

    @property
    def label(self) -> str:
        """The key's name in a sentence: ``recorded key`` or ``pending keypair``."""
        return self.value.replace("-", " ")


@dataclass(frozen=True, slots=True)
class DerivedId:
    """The id firmware 2.8 gives a node, worked out from a key it is known to hold.

    Attributes:
        new: The key-derived id.
        source: The key it is derived from.
    """

    new: NodeId
    source: IdSource


def _conflict_hint(old: NodeId, *, recorded: NodeId, pending: NodeId) -> str:
    """Say what to do when ``old``'s recorded key and pending keypair derive different ids.

    Never names ``old`` as the new id: a row already at one of the two
    ids has only the other to move to, or nothing to move.
    """
    if pending == old:
        return (
            f"{old.display} is the id its pending keypair derives, so the row is already where "
            "the device is once it holds that key: run `mesh provision` on it, which records "
            "the key."
        )
    if recorded == old:
        return (
            f"If the device now reports {pending.display}: `mesh db renumber {old.hex} "
            f"{pending.hex}`. If it is still at {old.display}, run `mesh provision` "
            "on it, which recovers or clears the pending keypair."
        )
    return (
        f"Name the id the device now reports: `mesh db renumber {old.hex} "
        f"{recorded.hex}` or `mesh db renumber {old.hex} {pending.hex}`."
    )


def derive_new_id(
    nodes: NodeRepository,
    keys: KeyRepository,
    *,
    old: NodeId,
    pending_public: bytes | None = None,
) -> DerivedId:
    """Work out the id firmware 2.8 gives ``old``'s node, for ``mesh db renumber OLD``.

    The id is derived (:func:`~meshprovision.nodeid.key_derived_id`) from
    ``old``'s recorded public key, or, without one, from the pending
    keypair an interrupted ``mesh provision`` left for it. Only the
    derivation is checked here; :func:`check_renumber` still applies every
    guard to the id returned.

    Args:
        nodes: The node repository.
        keys: The key repository.
        old: The id whose row is to move.
        pending_public: The public half of ``old``'s pending keypair, if any.

    Returns:
        The derived id and the key it comes from.

    Raises:
        NodeNotFoundError: If ``old`` has no row.
        RenumberRefusedError: If ``old``'s row is archived; if it has
            neither a recorded public key nor a pending keypair; if the two
            derive different ids (the device may hold either); or if the
            derived id is ``old`` itself (nothing to renumber).
    """
    _check_not_archived(nodes, old=old, new=None)
    stored = keys.find(ref_for(old.hex, KeyType.ADMIN_PUBLIC))
    recorded = None if stored is None else key_derived_id(stored.material())
    pending = None if pending_public is None else key_derived_id(pending_public)
    if recorded is not None and pending is not None and recorded != pending:
        _refuse(
            f"{old.display}'s recorded key derives {recorded.display}, but the pending keypair "
            f"an interrupted `mesh provision` left for it derives {pending.display}; the device "
            "may hold either.",
            old=old,
            new=None,
            hint=_conflict_hint(old, recorded=recorded, pending=pending),
        )
    if recorded is not None:
        derived = DerivedId(recorded, IdSource.RECORDED_KEY)
    elif pending is not None:
        derived = DerivedId(pending, IdSource.PENDING_KEYPAIR)
    else:
        _refuse(
            f"{old.display} has no recorded public key (nor a pending keypair), so the id "
            "firmware 2.8 derives for it is not known.",
            old=old,
            new=None,
            hint=(
                "Name the id the device now reports, after checking it is the same "
                f"hardware: `mesh db renumber {old.hex} NEW --force`."
            ),
        )
    if derived.new == old:
        _refuse(
            f"{old.display} is already at its key-derived id (firmware 2.8 derives "
            f"{old.display} from its {derived.source.label}): nothing to renumber.",
            old=old,
            new=old,
        )
    return derived


def check_renumber(
    nodes: NodeRepository,
    keys: KeyRepository,
    *,
    old: NodeId,
    new: NodeId,
    pending_public: bytes | None = None,
    new_has_pending: bool = False,
    force: bool = False,
) -> None:
    """Check that ``old``'s row may move to ``new``, before anything is changed.

    Args:
        nodes: The node repository.
        keys: The key repository.
        old: The id whose row moves.
        new: The id it moves to.
        pending_public: The public half of the pending keypair an
            interrupted ``mesh provision`` left for ``old``, if any.
        new_has_pending: Whether a pending keypair is already filed under
            ``new`` (a key some device may hold; never overwritten).
        force: Skip the proof that ``new`` derives from a key ``old``
            holds; the other guards still apply.

    Raises:
        NodeNotFoundError: If ``old`` has no row.
        RenumberRefusedError: If ``new`` is ``old``, reserved, or taken (a
            row, a key row under its references, or a pending keypair); if
            ``old``'s row is archived; or, without ``force``, if ``new`` is not the id
            derived from ``pending_public`` or from ``old``'s recorded
            public key (which no other node row may hold).
    """
    _check_not_archived(nodes, old=old, new=new)
    check_new_id(nodes, keys, old=old, new=new)
    if new_has_pending:
        _refuse(
            f"A pending keypair is already filed under {new.display}; it is not overwritten.",
            old=old,
            new=new,
            hint=(
                f"Run `mesh provision` on the device now reporting {new.display} first: it "
                "recovers or clears that keypair."
            ),
        )
    if not force:
        _check_proof(keys, old=old, new=new, pending_public=pending_public)


def check_new_id(nodes: NodeRepository, keys: KeyRepository, *, old: NodeId, new: NodeId) -> None:
    """Check that ``new`` is free for ``old``'s node: not ``old``, not reserved, unused.

    Args:
        nodes: The node repository.
        keys: The key repository.
        old: The id the node had (need not have a row).
        new: The id it is to have.

    Raises:
        RenumberRefusedError: If ``new`` is ``old``, reserved, has a row,
            or has key rows under its own references.
    """
    if new == old:
        _refuse(f"{old.display} already has that id.", old=old, new=new)
    if is_reserved_id(new):
        _refuse(f"{new.display} is reserved; no node can have it.", old=old, new=new)
    taken = nodes.find(new)
    if taken is not None and taken.is_archived:
        _refuse(
            f"Node {new.display} already has a row in the database, archived via `mesh db forget`.",
            old=old,
            new=new,
            hint=_ARCHIVED_NEW_HINT.format(old=old.display, new=new.display),
        )
    if taken is not None:
        _refuse(f"Node {new.display} already has a row in the database.", old=old, new=new)
    stray = [ref for ref in _own_refs(new) if keys.find(ref) is not None]
    if stray:
        _refuse(
            f"The Keys sheet already has {', '.join(stray)}; {new.display} is not free.",
            old=old,
            new=new,
        )


def is_derived_id(
    keys: KeyRepository, *, old: NodeId, new: NodeId, pending_public: bytes | None = None
) -> bool:
    """Tell whether ``new`` derives from a key ``old`` holds, whoever else holds it.

    Args:
        keys: The key repository.
        old: The id whose row moves.
        new: The id it moves to.
        pending_public: The public half of ``old``'s pending keypair, if any.

    Returns:
        Whether firmware 2.8 derives ``new`` from ``old``'s recorded public
        key or its pending keypair.
    """
    stored = keys.find(ref_for(old.hex, KeyType.ADMIN_PUBLIC))
    held = (pending_public, None if stored is None else stored.material())
    return any(public is not None and key_derived_id(public) == new for public in held)


def _check_proof(
    keys: KeyRepository, *, old: NodeId, new: NodeId, pending_public: bytes | None
) -> None:
    """Refuse unless ``new`` derives from a key ``old`` holds (see :func:`check_renumber`)."""
    if pending_public is not None and key_derived_id(pending_public) == new:
        return
    hint = _FORCE_HINT.format(old=old.display, new=new.display)
    stored = keys.find(ref_for(old.hex, KeyType.ADMIN_PUBLIC))
    if stored is None:
        _refuse(
            f"{old.display} has no recorded public key, so {new.display} cannot be checked "
            "against the id firmware 2.8 derives from it.",
            old=old,
            new=new,
            hint=hint,
        )
    material = stored.material()
    sharing = sorted(
        record.owner_node_id
        for record in keys.of_type(KeyType.ADMIN_PUBLIC)
        if record.owner_node_id != old.hex
        and is_canonical_node_owner(record.owner_node_id)
        and record.material() == material
    )
    if sharing:
        _refuse(
            f"{old.display}'s recorded public key is also recorded for {', '.join(sharing)}, "
            "so the id derived from it does not tell which node moved.",
            old=old,
            new=new,
            hint=hint,
        )
    derived = key_derived_id(material)
    if derived != new:
        _refuse(
            f"{new.display} is not the id firmware 2.8 derives from {old.display}'s recorded "
            f"public key ({derived.display}).",
            old=old,
            new=new,
            hint=hint,
        )


def _move_keys(keys: KeyRepository, *, old: NodeId, new: NodeId) -> tuple[str, ...]:
    """Re-file ``old``'s own key rows under ``new``, keeping everything but the reference."""
    moved = []
    for key_type in KeyType:
        record = keys.find(ref_for(old.hex, key_type))
        if record is None:
            continue
        keys.delete(record.key_ref)
        keys.upsert(
            KeyRecord(
                key_ref=ref_for(new.hex, key_type),
                owner_node_id=new.hex,
                key_type=key_type,
                key_value=record.key_value,
                created_ts=record.created_ts,
                origin=record.origin,
            )
        )
        moved.append(ref_for(new.hex, key_type))
    return tuple(moved)


def _renamed(refs: tuple[str, ...], renames: Mapping[str, str]) -> tuple[str, ...]:
    """Return ``refs`` with every reference in ``renames`` replaced, order kept."""
    return tuple(renames.get(ref, ref) for ref in refs)


def renumber_rows(
    nodes: NodeRepository,
    keys: KeyRepository,
    *,
    old: NodeId,
    new: NodeId,
    now: datetime,
    derived: bool = True,
) -> Renumbered:
    """Move ``old``'s row, key rows and key references to ``new``, in memory only.

    Call :func:`check_renumber` first; the caller saves.

    Args:
        nodes: The node repository.
        keys: The key repository, sharing ``nodes``' database session.
        old: The id whose row moves.
        new: The id it moves to.
        now: The time recorded on every changed row, and in the note.
        derived: Whether ``new`` is known to derive from the node's key,
            for the note (see :func:`is_derived_id`).

    Returns:
        What was moved.

    Raises:
        NodeNotFoundError: If ``old`` has no row.
    """
    record = nodes.get(old)
    moved = _move_keys(keys, old=old, new=new)
    renames = dict(zip(_own_refs(old), _own_refs(new), strict=True))
    note = renumber_note(old, until=now, derived=derived)
    nodes.delete(old)
    nodes.upsert(
        record.with_updates(
            node_id=new.hex,
            notes=append_note(record.notes, note),
            authorized_admin_keys=_renamed(record.authorized_admin_keys, renames),
        ),
        now=now,
    )
    referencing = []
    for other in nodes.all():
        refs = _renamed(other.authorized_admin_keys, renames)
        if refs != other.authorized_admin_keys:
            nodes.upsert(other.with_updates(authorized_admin_keys=refs), now=now)
            referencing.append(other.node_id)
    return Renumbered(
        old=old, new=new, keys=moved, referencing=tuple(sorted(referencing)), note=note
    )

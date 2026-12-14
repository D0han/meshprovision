"""``--discard-extra-content``: let a write command save over content mesh does not keep.

Every save rebuilds the database from the ``Nodes`` and ``Keys`` columns alone (only
``Nodes.notes`` is there for the operator's own text), so a write command refuses a
file holding anything else (see
:meth:`~meshprovision.db.ods.OdsDatabase.refuse_if_save_would_delete_content`). This
flag is the explicit override, shared by every command that writes the database:
before the command does anything else, the file as it is now is copied into its
backup directory (:func:`~meshprovision.db.backups.create_backup`, pruning nothing),
the operator is warned what the save deletes and where the copy is, and ``--json``
reports the same as ``discarded_extra_content``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Final

import click

from meshprovision.db import backups

if TYPE_CHECKING:
    from meshprovision.db.ods import OdsDatabase

__all__ = [
    "DISCARD_FLAG",
    "DiscardedContent",
    "discard_extra_content",
    "discard_extra_content_option",
    "discard_warning",
    "discarded_json",
]

DISCARD_FLAG: Final[str] = "--discard-extra-content"

discard_extra_content_option: Final = click.option(
    DISCARD_FLAG,
    "discard_extra_content",
    is_flag=True,
    default=False,
    help=(
        "Save even though the database holds content mesh does not keep (another sheet, "
        "a column right of the last one, a comment, a drawing, a value a merge hid): the "
        "save deletes it. The file as it is now is backed up first."
    ),
)
"""The shared option; the command receives it as ``discard_extra_content``."""


@dataclass(frozen=True, slots=True)
class DiscardedContent:
    """What a ``--discard-extra-content`` session lets its save delete.

    Attributes:
        places: Every place the content sits, as
            :meth:`~meshprovision.db.ods.OdsDatabase.extra_content_places` names it.
        backup: The copy of the file taken before the command did anything else.
    """

    places: tuple[str, ...]
    backup: Path


def discard_extra_content(db: OdsDatabase, path: Path) -> DiscardedContent | None:
    """Back up a database holding extra content, instead of refusing it.

    Called with the write lock held, right after the load, in place of
    :meth:`~meshprovision.db.ods.OdsDatabase.refuse_if_save_would_delete_content`.

    Args:
        db: The loaded, locked database session.
        path: The database path, as configured (what the backup is named after).

    Returns:
        ``None`` when the file holds nothing a save would delete (no backup is
        taken then), else the places and the backup's path.

    Raises:
        AtomicWriteError: If the backup cannot be written; the command then
            stops before it changes anything.
    """
    places = db.extra_content_places()
    if not places:
        return None
    info = backups.create_backup(path, retention=0)
    if info is None:  # pragma: no cover - the file was just loaded under the lock
        return None
    return DiscardedContent(places=places, backup=info.path)


def discard_warning(path: Path, discarded: DiscardedContent) -> str:
    """Tell the operator what the save will delete, and where the copy is.

    Args:
        path: The database path.
        discarded: What :func:`discard_extra_content` found.

    Returns:
        The warning text.
    """
    return (
        f"{DISCARD_FLAG}: {path} holds content mesh does not keep: "
        f"{'; '.join(discarded.places)}. When this command saves the database, the save "
        f"deletes it. The file as it was before this command is at {discarded.backup}."
    )


def discarded_json(discarded: DiscardedContent | None) -> dict[str, object] | None:
    """Render :class:`DiscardedContent` for a command's ``--json`` document.

    Args:
        discarded: What the session lets its save delete, or ``None``.

    Returns:
        ``None`` when nothing is discarded, else ``{"places": [...], "backup": "..."}``.
    """
    if discarded is None:
        return None
    return {"places": list(discarded.places), "backup": str(discarded.backup)}

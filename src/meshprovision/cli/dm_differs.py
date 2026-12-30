"""Notes in the journal where a node's own answer differs from its row and is not written.

``mesh db learned --differs`` lists such a line until the cell changes or the node settles it.
Names no transport and no send API (``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from meshprovision.cli.recording import row_name
from meshprovision.dm.autorecord import source_of
from meshprovision.learn.decide import Skip, Trust
from meshprovision.learn.journal import (
    Entry,
    EntryKind,
    append_entries,
    database_name,
    open_differences,
    read_entries,
)

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.dm.store import StoredReply
    from meshprovision.learn.decide import Change

__all__ = ["end_image_doubt", "note_difference"]


def _open(ctx: CliContext, cache_dir: Path, node: str, column: str) -> Entry | None:
    entries = read_entries(cache_dir, database_name(ctx.settings.db_path))
    return open_differences(entries).get((node, column))


def note_difference(
    ctx: CliContext,
    cache_dir: Path,
    row: NodeRecord,
    change: Change,
    reply: StoredReply,
    reason: Skip | None = None,
) -> None:
    """Add a difference to the journal, unless it is there.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        row: The node's row.
        change: What the row has and what the reply says.
        reply: The reply.
        reason: Why a column mesh does write was left out.
    """
    noted = _open(ctx, cache_dir, row.node_id, change.column)
    if noted is not None and (noted.before, noted.after, noted.reason) == (
        change.before,
        change.after,
        reason,
    ):
        return
    entry = Entry(
        EntryKind.DIFFERS,
        datetime.now(tz=UTC),
        database_name(ctx.settings.db_path),
        row.node_id,
        row_name(row),
        change.column,
        change.before,
        change.after,
        source_of(reply),
        Trust.DIRECT,
        reply.stored_at,
        reason,
    )
    append_entries(cache_dir, [entry])


def end_image_doubt(ctx: CliContext, cache_dir: Path, row: NodeRecord, reply: StoredReply) -> None:
    """End the note about an image that may not run: the node said what runs.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        row: The node's row.
        reply: The reply that settles it.
    """
    noted = _open(ctx, cache_dir, row.node_id, "firmware_version")
    if noted is None or noted.reason is not Skip.IMAGE_IN_DOUBT:
        return
    entry = Entry(
        EntryKind.AGREES,
        datetime.now(tz=UTC),
        noted.database,
        row.node_id,
        row_name(row),
        noted.column,
        row.firmware_version,
        row.firmware_version,
        source_of(reply),
        Trust.DIRECT,
        reply.stored_at,
    )
    append_entries(cache_dir, [entry])

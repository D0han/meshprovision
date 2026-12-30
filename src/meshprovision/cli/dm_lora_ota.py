"""Says so when a node answered as only a build with LoRaOTA does and its row tells otherwise.

``lora_ota`` is no cell to write: it follows from ``build_env``, and an answer to ``!ota`` does
not name the build. So the difference is a remark, and for a recorded build a line in the journal
that ``mesh db learned --differs`` lists until an answer to ``!ver`` gives the build.
Names no transport and no send API (``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

from meshprovision.cli.recording import has_database, row_name
from meshprovision.dm.autorecord import OTA_REPLY_SOURCE
from meshprovision.dm.parse import SEED_RESULT_PARSER, DmCommand, parse_reply
from meshprovision.errors import MeshprovisionError
from meshprovision.learn.decide import Trust
from meshprovision.learn.journal import (
    Entry,
    EntryKind,
    append_entries,
    database_name,
    open_differences,
    read_entries,
)
from meshprovision.lora_ota import LoraOta
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.dm.store import StoredReply

__all__ = ["note_lora_ota"]

_COLUMN: Final[str] = "lora_ota"
_ANY: Final[str] = f"{LoraOta.NODE} or {LoraOta.HUB}"
"""What such an answer shows; it does not tell the two apart."""


def note_lora_ota(
    ctx: CliContext, cache_dir: Path, reply: StoredReply, *, sender_key: bytes | None
) -> None:
    """Say that a reply shows LoRaOTA where the row has none. Never fails, never writes the row.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        reply: A reply just stored.
        sender_key: The key it came under, ``b""`` when none is known; ``None`` for a reply that
            the operator says is the node's.
    """
    parsed = parse_reply(reply.command, reply.parts)
    is_ota = (parsed.parser or "").startswith(f"{DmCommand.OTA}/")
    if parsed.unparsed or not (is_ota or parsed.parser == SEED_RESULT_PARSER):
        return
    # Only a remark: without a database that loads there is nothing to compare with.
    with contextlib.suppress(MeshprovisionError, OSError, ValueError):
        if not has_database(ctx):
            return
        with ctx.open_database(refresh_copy=False, is_quiet=True) as db:
            row = db.nodes.find(reply.node)
            recorded_key = (
                b"" if row is None else db.keys.public_key_map().get(row.public_key_ref, b"")
            )
        if row is None or row.is_archived or row.lora_ota in (LoraOta.NODE, LoraOta.HUB):
            return
        if sender_key is not None and not (sender_key and sender_key == recorded_key):
            return
        build = terminal_safe(row.build_env.strip())
        why = (
            f"but the build recorded for it, {build}, has none"
            if build
            else "but no build is recorded for it"
        )
        ctx.info(
            f"note: {row_name(row)} has LoRaOTA, as this reply shows, {why}. A reply to ver "
            "records the build."
        )
        if build:
            _note_difference(ctx, cache_dir, row, reply)


def _note_difference(ctx: CliContext, cache_dir: Path, row: NodeRecord, reply: StoredReply) -> None:
    """Add the difference to the journal, unless it is there."""
    database = database_name(ctx.settings.db_path)
    recorded = "" if row.lora_ota is None else row.lora_ota.value
    noted = open_differences(read_entries(cache_dir, database)).get((row.node_id, _COLUMN))
    if noted is not None and (noted.before, noted.after) == (recorded, _ANY):
        return
    entry = Entry(
        EntryKind.DIFFERS,
        datetime.now(tz=UTC),
        database,
        row.node_id,
        row_name(row),
        _COLUMN,
        recorded,
        _ANY,
        OTA_REPLY_SOURCE,
        Trust.DIRECT,
        reply.stored_at,
    )
    append_entries(cache_dir, [entry])

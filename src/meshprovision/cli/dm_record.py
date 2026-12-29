"""Writes what a node answered about its firmware to its database row; ``mesh dm record``.

The one place where ``mesh dm`` writes the database. ``ask --transmit``, ``listen`` and
``import`` call :func:`record_reply` once a reply is stored. Whether the reply may change the
row is decided in :mod:`meshprovision.dm.autorecord`; :mod:`meshprovision.cli.recording` writes
it, under the lock for one save only, also while ``listen`` runs for an hour.

:func:`record_reply` never fails for the database's sake: the reply is stored already, and
``mesh dm record NODE`` writes what it states later. That command does the same on request, with
the usual errors and exit codes.

Like ``mesh fleet set`` neither touches ``last_updated_ts``: nobody read the device's settings.
Names no transport and no send API (``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Final

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    node_id_callback,
    pass_cli,
)
from meshprovision.cli.db_discard import (
    DISCARD_FLAG,
    discard_extra_content_option,
    discarded_json,
)
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.recording import (
    Judged,
    has_database,
    print_changes,
    record_observations,
    row_name,
    save_changes,
)
from meshprovision.db.fleets import require_active_node
from meshprovision.dm.autorecord import (
    REPLY_SOURCE,
    Decision,
    Skip,
    decide,
    is_unproven,
    latest_facts_reply,
)
from meshprovision.dm.parse import DmCommand, device_facts, parse_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import DmReplyError, MeshprovisionError
from meshprovision.learn.decide import Fact, Known, Trust
from meshprovision.learn.journal import database_name, known_by_column, read_entries
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.cli.db_discard import DiscardedContent
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.dm.store import StoredReply
    from meshprovision.nodeid import NodeId

__all__ = [
    "RecordMode",
    "Recorded",
    "dm_record",
    "record_mode",
    "record_option",
    "record_reply",
    "say_interrupted",
]

_WHY: Final[Mapping[Skip, str]] = {
    Skip.NOT_READ: "this is no ver reply in a format mesh knows",
    Skip.NOT_IN_DATABASE: "{name} is not in the database",
    Skip.ARCHIVED: "{name} is archived",
    Skip.NO_KEY: "no key shows that {name} sent it",
    Skip.WRONG_KEY: "it came under another key than the one recorded for {name}",
    Skip.PARTLY_READ: "mesh cannot read all of the reply",
    Skip.FUTURE_DATED: "the reply is dated in the future: is the clock right?",
    Skip.NOT_NEWEST: "a newer reply of {name} is stored",
    Skip.ROW_IS_NEWER: "the row of {name} was updated later than the reply was stored",
    Skip.NO_DATABASE: "there is no database",
    Skip.DATABASE_BUSY: "database busy",
    Skip.DATABASE_ERROR: "the database could not be read or written",
}

_CAN_FOLLOW: Final[frozenset[Skip]] = frozenset(
    {Skip.NO_KEY, Skip.PARTLY_READ, Skip.DATABASE_BUSY, Skip.DATABASE_ERROR}
)
"""Where ``mesh dm record`` can do it after all."""

record_option: Final = click.option(
    "--record/--no-record",
    "record",
    default=None,
    help=(
        "Whether a ver reply updates the firmware version, build and bootloader version in the "
        "node's database row. It does by default; MESHPROVISION_NO_AUTO_RECORD=1 turns that off."
    ),
)
"""The shared option; the command receives ``None`` when neither is given."""


@dataclass(frozen=True, slots=True)
class RecordMode:
    """Whether and how to write a reply's facts to the database.

    Attributes:
        is_on: Whether to do it.
        discard_extra_content: Whether to save over content mesh does not keep.
    """

    is_on: bool = True
    discard_extra_content: bool = False


@dataclass(frozen=True, slots=True)
class Recorded:
    """What was written of a reply.

    Attributes:
        facts: What the reply states, when the row has it now; else empty.
        changed: The columns that changed.
        discarded: What ``--discard-extra-content`` let go.
        skip: Why it was not written; ``None`` also for a reply that states no such facts.
    """

    facts: Mapping[str, str] = field(default_factory=dict)
    changed: tuple[str, ...] = ()
    discarded: DiscardedContent | None = None
    skip: Skip | None = None

    def to_json_dict(self) -> dict[str, object]:
        """Render it for ``--json``."""
        return {
            "recorded": dict(self.facts) or None,
            "changed": list(self.changed),
            "not_recorded": None if self.skip is None else self.skip.value,
            "discarded_extra_content": discarded_json(self.discarded),
        }


def record_mode(
    ctx: CliContext, record: bool | None, *, discard_extra_content: bool = False
) -> RecordMode:
    """Put the options and the setting together.

    Args:
        ctx: The shared CLI context.
        record: From ``--record``/``--no-record``, ``None`` without either.
        discard_extra_content: From ``--discard-extra-content``.

    Raises:
        click.UsageError: If content may be discarded by a save that is turned off.
    """
    is_on = not ctx.settings.no_auto_record if record is None else record
    if discard_extra_content and not is_on:
        raise click.UsageError(
            f"{DISCARD_FLAG} only applies when the reply is recorded, which --no-record or "
            "MESHPROVISION_NO_AUTO_RECORD turned off."
        )
    return RecordMode(is_on, discard_extra_content)


def record_reply(
    ctx: CliContext,
    cache_dir: Path,
    reply: StoredReply,
    mode: RecordMode,
    *,
    sender_key: bytes | None = None,
) -> Recorded:
    """Write what a reply just stored states to its node's row, and say what changed.

    What keeps it from being written, a locked or broken database included, is said and is no
    error. Nothing is said when the row has it all already. An interrupt goes on to the caller,
    once it is said how to record the reply later.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        reply: The reply.
        mode: Whether and how.
        sender_key: The key it came under, ``b""`` when none is known; ``None`` for a reply
            that the operator says is the node's.

    Raises:
        KeyboardInterrupt: On Ctrl-C, or on a signal that counts as one.
    """
    parsed = parse_reply(reply.command, reply.parts)
    if not mode.is_on:
        return Recorded(skip=Skip.TURNED_OFF if device_facts(parsed) else None)
    if not device_facts(parsed):
        if "ota_state" in parsed.fields:
            _note_unknown_build(ctx, reply.node)
        if reply.command is not DmCommand.VER:
            return Recorded()
        return _not_recorded(ctx, reply.node.display, reply.node, Skip.NOT_READ)

    seen: list[tuple[NodeRecord | None, Decision]] = []  # what each look at the database found

    def judge(db: DbSession) -> tuple[Judged, ...]:
        row = db.nodes.find(reply.node)
        ref = "" if row is None else row.public_key_ref
        decision = decide(
            row,
            reply,
            ReplyStore(cache_dir / REPLIES_DIRNAME).of_node(reply.node).replies,
            now=time.time(),
            sender_key=sender_key,
            recorded_key=db.keys.public_key_map().get(ref, b""),
            known=_known(ctx, cache_dir, reply.node),
        )
        seen.append((row, decision))
        return () if row is None else (_judged(row, reply, decision),)

    try:
        outcome = record_observations(
            ctx, cache_dir, judge, discard_extra_content=mode.discard_extra_content
        )
    except KeyboardInterrupt:
        say_interrupted(ctx, reply, mode)
        raise
    row, decision = seen[-1] if seen else (None, Decision())
    name = _name(row, reply.node)
    if outcome.skip is not None:
        return _not_recorded(ctx, name, reply.node, outcome.skip, outcome.why)
    if row is None or (decision.skip is not None and decision.changes):
        return _not_recorded(ctx, name, reply.node, decision.skip or Skip.NOT_IN_DATABASE)
    if decision.skip is not None:
        return Recorded(skip=decision.skip)
    for judged, after in outcome.written:
        print_changes(ctx, "recorded", judged.row, after, judged.changes)
    changed = tuple(c.column for judged, _ in outcome.written for c in judged.changes)
    return Recorded(decision.settled, changed, outcome.discarded)


def say_interrupted(ctx: CliContext, reply: StoredReply, mode: RecordMode) -> None:
    """Say how to record a stored reply when an interrupt came before that was surely done.

    Args:
        ctx: The shared CLI context.
        reply: The reply; nothing is said of one that states no such facts.
        mode: Whether it was to be recorded at all.
    """
    if mode.is_on and device_facts(parse_reply(reply.command, reply.parts)):
        ctx.warn(
            f"interrupted: the answer of {reply.node.display} is stored but may not be recorded; "
            f"run `mesh dm record {reply.node.hex}`"
        )


def _known(ctx: CliContext, cache_dir: Path, node: NodeId) -> Mapping[str, tuple[Known, ...]]:
    """Return what mesh recorded of a node's cells by itself before."""
    return known_by_column(read_entries(cache_dir, database_name(ctx.settings.db_path)), node.hex)


def _judged(row: NodeRecord, reply: StoredReply, decision: Decision) -> Judged:
    """Put a decision in the form the writer takes; with a skip nothing is to be written."""
    facts = {
        name: Fact(value, REPLY_SOURCE, reply.stored_at) for name, value in decision.facts.items()
    }
    changes = decision.changes if decision.skip is None else ()
    return Judged(row, Trust.DIRECT, facts, changes)


def _name(row: NodeRecord | None, node: NodeId) -> str:
    """Return what a line calls a node, on one line."""
    return terminal_safe(node.display) if row is None else row_name(row)


def _not_recorded(ctx: CliContext, name: str, node: NodeId, skip: Skip, why: str = "") -> Recorded:
    """Say why a reply was not recorded, and how to do it later if that can help."""
    reason = why or _WHY[skip].format(name=name)
    later = f"; run `mesh dm record {node.hex}`" if skip in _CAN_FOLLOW else ""
    say = ctx.warn if skip in (Skip.DATABASE_BUSY, Skip.DATABASE_ERROR) else ctx.info
    say(f"not recorded ({terminal_safe(reason)}){later}")
    return Recorded(skip=skip)


def _note_unknown_build(ctx: CliContext, node: NodeId) -> None:
    """Say so when a node answered about LoRaOTA and its row does not name its build."""
    # Only a remark: without a database that loads there is nothing to compare with.
    with contextlib.suppress(MeshprovisionError, OSError, ValueError):
        if not has_database(ctx):
            return
        with ctx.open_database(refresh_copy=False, is_quiet=True) as db:
            row = db.nodes.find(node)
        if row is not None and not row.is_archived and not row.build_env.strip():
            ctx.info(
                f"note: {_name(row, node)} has LoRaOTA, as this reply shows, but no build is "
                "recorded for it. A reply to ver records that."
            )


def _print_doubts(ctx: CliContext, name: str, reply: StoredReply, recorded_key: bytes) -> None:
    """Say why such a reply is not recorded without a request, if so."""
    if is_unproven(reply, recorded_key):
        ctx.warn(f"Nothing proves that {name} sent it: the node has no recorded key ({reply.id}).")
    if parse_reply(reply.command, reply.parts).unparsed:
        ctx.warn(f"mesh cannot read all of it; the lines it cannot read are left out ({reply.id}).")


@click.command(
    name="record",
    cls=MeshCommand,
    epilog=examples("mesh dm record deadbe01 --dry-run", "mesh dm record deadbe01"),
    context_settings=CONTEXT_SETTINGS,
)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@click.option(
    "--dry-run", is_flag=True, default=False, help="Show what would change, and write nothing."
)
@discard_extra_content_option
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@pass_cli
@handle_cli_errors
def dm_record(
    ctx: CliContext,
    *,
    node_id: NodeId,
    dry_run: bool,
    discard_extra_content: bool,
    json_output: bool,
) -> None:
    """Write what a node last answered about its firmware to its database row.

    Goes by the newest stored reply of NODE to ver: its firmware version,
    build and bootloader version. mesh dm ask, listen and import do that by
    themselves; this is for a reply they left out, such as with --no-record or
    while another command held the database. Lines of the reply that mesh
    cannot read are left aside.

    Offline: it sends nothing.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node.
        dry_run: Whether to write nothing, from ``--dry-run``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        DmReplyError: If no stored reply states these facts, or the row was
            updated later than the newest one that does (exit code 2).
        NodeNotFoundError: If the node has no row (exit code 3).
        NodeArchivedError: If it is archived (exit code 5).
        DbError: If the database cannot be read or written (exit code 4).
    """
    cache_dir = ctx.trusted_cache_dir(create=False)
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    with ctx.open_database(
        for_write=not dry_run, discard_extra_content=discard_extra_content and not dry_run
    ) as db:
        row = require_active_node(db.nodes, node_id)
        now = time.time()
        replies = store.of_node(node_id).replies
        reply = latest_facts_reply(replies, now=now)
        if reply is None:
            raise DmReplyError(
                f"No stored reply of {node_id.display} states what it runs.",
                hint=(
                    f"`mesh dm import {node_id.hex} ver FILE` stores one you got in the phone app."
                ),
            )
        key = db.keys.public_key_map().get(row.public_key_ref, b"")
        known = _known(ctx, cache_dir, node_id)
        decision = decide(row, reply, replies, now=now, allow_partly_read=True, known=known)
        if decision.changes and decision.skip is not None:
            why = _WHY[decision.skip].format(name=_name(row, node_id))
            raise DmReplyError(f"Not recorded: {why}.")
        after = row.with_updates(**{c.column: c.after for c in decision.changes})
        if not dry_run:
            save_changes(ctx, cache_dir, db, (_judged(row, reply, decision),))
    print_changes(ctx, "would record" if dry_run else "recorded", row, after, decision.changes)
    if decision.changes:
        _print_doubts(ctx, _name(row, node_id), reply, key)
    else:
        ctx.info(f"The database already has what {_name(row, node_id)} answered ({reply.id}).")
    if json_output:
        echo_json(
            {
                "id": reply.id,
                "node_id": node_id.hex,
                "dry_run": dry_run,
                "stated": dict(decision.facts),
                "changed": [change.column for change in decision.changes],
                "discarded_extra_content": discarded_json(db.discarded),
            }
        )
        return
    ctx.require_report_written()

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
import dataclasses
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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
from meshprovision.cli.dm_differs import end_image_doubt, note_difference
from meshprovision.cli.dm_lora_ota import note_lora_ota
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.recording import (
    Judged,
    Recorded,
    has_database,
    print_changes,
    record_observations,
    row_name,
    save_changes,
)
from meshprovision.db.fleets import require_active_node
from meshprovision.dm.autorecord import (
    IMAGE_DOUBTS,
    Decision,
    Skip,
    decide,
    decide_stored,
    is_unproven,
    source_of,
    stated_facts,
)
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import DmReplyError, MeshprovisionError
from meshprovision.learn.decide import Change, Fact, Known, Trust
from meshprovision.learn.journal import database_name, known_by_column, read_entries
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.dm.autorecord import StoredDecision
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
    "show_unrecorded",
]

_WHY: Final[Mapping[Skip, str]] = {
    Skip.NOT_READ: "this is no ver reply in a format mesh knows",
    Skip.IMAGE_LEFT_OVER: (
        "{name} had that image installed already when it answered to ver that it runs another "
        "version"
    ),
    Skip.IMAGE_IN_DOUBT: (
        "{name} calls the image it holds installed, but nothing shows that it was installed "
        "after the other version was seen there; an answer to ver tells"
    ),
    Skip.HUB_IMAGE: "{name} is a hub, which holds images for other boards",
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
        "node's database row, and an ota reply the version of an installed image. They do by "
        "default; MESHPROVISION_NO_AUTO_RECORD=1 turns that off."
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
    has_facts = bool(stated_facts(reply))
    if not mode.is_on:
        return _left_out(ctx, cache_dir, reply) if has_facts else Recorded()
    note_lora_ota(ctx, cache_dir, reply, sender_key=sender_key)
    if not has_facts:
        if reply.command is not DmCommand.VER:
            return Recorded()
        return _not_recorded(ctx, reply.node.display, reply.node, Skip.NOT_READ)
    return _record_facts(ctx, cache_dir, reply, mode, sender_key)


def _record_facts(
    ctx: CliContext,
    cache_dir: Path,
    reply: StoredReply,
    mode: RecordMode,
    sender_key: bytes | None,
) -> Recorded:
    """Write the facts of a reply that states some, as :func:`record_reply` describes."""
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
    if outcome.skip is None and row is not None:
        _settle(ctx, cache_dir, row, reply, decision)
    name = _name(row, reply.node)
    if outcome.skip is not None:
        return _not_recorded(ctx, name, reply.node, outcome.skip, outcome.why)
    if row is None or (decision.skip is not None and decision.changes):
        left = _not_recorded(ctx, name, reply.node, decision.skip or Skip.NOT_IN_DATABASE)
        return dataclasses.replace(left, doubt=_doubt_of(decision.skip))
    if decision.skip is not None:
        return Recorded(skip=decision.skip, doubt=_doubt_of(decision.skip))
    for judged, after in outcome.written:
        print_changes(ctx, "recorded", judged.row, after, judged.changes)
    changed = tuple(c.column for judged, _ in outcome.written for c in judged.changes)
    return Recorded(decision.settled, changed, outcome.discarded)


def _doubt_of(skip: Skip | None) -> Skip | None:
    return skip if skip in IMAGE_DOUBTS or skip is Skip.HUB_IMAGE else None


def _left_out(ctx: CliContext, cache_dir: Path, reply: StoredReply) -> Recorded:
    """Say for the hints what recording would have come to; writes nothing."""
    with contextlib.suppress(MeshprovisionError, OSError, ValueError):
        found = _find(ctx, cache_dir, reply.node)
        if found is not None:
            doubt = next((_doubt_of(skip) for held, skip in found[1].held if held == reply), None)
            return Recorded(skip=Skip.TURNED_OFF, doubt=doubt, would_change=bool(found[1].changes))
    return Recorded(skip=Skip.TURNED_OFF)


def _find(
    ctx: CliContext, cache_dir: Path, node: NodeId
) -> tuple[NodeRecord, StoredDecision] | None:
    """Return what the stored replies would change; ``None`` without a database or a row."""
    if not has_database(ctx):
        return None
    with ctx.open_database(refresh_copy=False, is_quiet=True) as db:
        row = db.nodes.find(node)
    if row is None:
        return None
    replies = ReplyStore(cache_dir / REPLIES_DIRNAME).of_node(node).replies
    known = _known(ctx, cache_dir, node)
    return row, decide_stored(row, replies, now=time.time(), known=known)


def _settle(
    ctx: CliContext, cache_dir: Path, row: NodeRecord, reply: StoredReply, decision: Decision
) -> None:
    """Note an image that may not run for ``mesh db learned --differs``, or end that note."""
    if decision.skip is Skip.IMAGE_IN_DOUBT:
        for change in decision.changes:
            note_difference(ctx, cache_dir, row, change, reply, decision.skip)
    elif decision.skip is Skip.IMAGE_LEFT_OVER or (
        decision.skip is None and "firmware_version" in decision.settled
    ):
        end_image_doubt(ctx, cache_dir, row, reply)


def say_interrupted(ctx: CliContext, reply: StoredReply, mode: RecordMode) -> None:
    """Say how to record a stored reply when an interrupt came before that was surely done.

    Args:
        ctx: The shared CLI context.
        reply: The reply; nothing is said of one that states no such facts.
        mode: Whether it was to be recorded at all.
    """
    if mode.is_on and stated_facts(reply):
        ctx.warn(
            f"interrupted: the answer of {reply.node.display} is stored but may not be recorded; "
            f"run `mesh dm record {reply.node.hex}`"
        )


def _known(ctx: CliContext, cache_dir: Path, node: NodeId) -> Mapping[str, tuple[Known, ...]]:
    """Return what mesh recorded of a node's cells by itself before."""
    return known_by_column(read_entries(cache_dir, database_name(ctx.settings.db_path)), node.hex)


def _judged(row: NodeRecord, reply: StoredReply, decision: Decision) -> Judged:
    """Put a decision in the form the writer takes; with a skip nothing is to be written."""
    source = source_of(reply)
    facts = {name: Fact(value, source, reply.stored_at) for name, value in decision.facts.items()}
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


def show_unrecorded(ctx: CliContext, cache_dir: Path, node: NodeId) -> None:
    """Say what :func:`dm_record` would write of a node's stored replies; changes nothing.

    Nothing is said when none states a fact, the node has no active row or the database cannot
    be read: this only follows what the caller printed.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        node: The node.
    """
    with contextlib.suppress(MeshprovisionError, OSError, ValueError):
        looked = _find(ctx, cache_dir, node)
        if looked is None:
            return
        row, found = looked
        after = row.with_updates(**{c.column: c.after for c in found.changes})
        print_changes(ctx, "not in the database", row, after, found.changes, facts=found.facts)
        if found.changes:
            ctx.info(f"`mesh dm record {node.hex}` writes that.")
        elif found.replies:
            ctx.info(f"The database has what {row_name(row)} answered about its firmware.")
        _say_held(ctx, row_name(row), found)


def _say_held(ctx: CliContext, name: str, found: StoredDecision) -> None:
    """Say why the version of an installed image is left aside, if so."""
    for reply, skip in found.held:
        if skip in IMAGE_DOUBTS:
            ctx.info(f"left aside: {_WHY[skip].format(name=name)} ({reply.id}).")


def _print_doubts(
    ctx: CliContext, name: str, replies: Sequence[StoredReply], recorded_key: bytes
) -> None:
    """Say why such replies are not recorded without a request, if so."""
    for reply in replies:
        if is_unproven(reply, recorded_key):
            ctx.warn(
                f"Nothing proves that {name} sent it: the node has no recorded key ({reply.id})."
            )
        if parse_reply(reply.command, reply.parts).unparsed:
            ctx.warn(
                f"mesh cannot read all of it; the lines it cannot read are left out ({reply.id})."
            )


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
    build and bootloader version. A later reply to ota gives the version when
    it calls a newer image installed and something shows that this happened
    after the recorded version was seen. mesh dm ask, listen and import do
    that by themselves; this is for a reply they left out, such as with
    --no-record or while another command held the database. Lines of a reply
    that mesh cannot read are left aside.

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
        replies = store.of_node(node_id).replies
        known = _known(ctx, cache_dir, node_id)
        found = decide_stored(row, replies, now=time.time(), known=known)
        name = _name(row, node_id)
        if not found.replies and not dry_run:
            _settle_stored(ctx, cache_dir, row, found)
        _require_facts(found, node_id, name)
        key = db.keys.public_key_map().get(row.public_key_ref, b"")
        after = row.with_updates(**{c.column: c.after for c in found.changes})
        if not dry_run:
            save_changes(
                ctx, cache_dir, db, (Judged(row, Trust.DIRECT, found.facts, found.changes),)
            )
    if not dry_run:
        _settle_stored(ctx, cache_dir, row, found)
    print_changes(ctx, "would record" if dry_run else "recorded", row, after, found.changes)
    newest = (found.replies or tuple(reply for reply, _ in found.held))[-1]
    if found.changes:
        _print_doubts(ctx, name, found.replies, key)
    else:
        ctx.info(f"The database already has what {name} answered ({newest.id}).")
    _say_held(ctx, name, found)
    if json_output:
        echo_json(
            {
                "id": newest.id,
                "node_id": node_id.hex,
                "dry_run": dry_run,
                "stated": {column: fact.value for column, fact in found.facts.items()},
                "changed": [change.column for change in found.changes],
                "discarded_extra_content": discarded_json(db.discarded),
            }
        )
        return
    ctx.require_report_written()


def _settle_stored(
    ctx: CliContext, cache_dir: Path, row: NodeRecord, found: StoredDecision
) -> None:
    """Do for all stored replies what :func:`_settle` does for one."""
    after = row.with_updates(**{c.column: c.after for c in found.changes})
    for reply, skip in found.held:
        if skip is Skip.IMAGE_IN_DOUBT:
            image = stated_facts(reply)["firmware_version"]
            change = Change("firmware_version", after.firmware_version, image)
            note_difference(ctx, cache_dir, after, change, reply, skip)
            return
    if found.replies:
        end_image_doubt(ctx, cache_dir, after, found.replies[-1])


def _require_facts(found: StoredDecision, node: NodeId, name: str) -> None:
    """Refuse when no stored reply counts.

    Raises:
        DmReplyError: If none states a fact, or something is against each that does.
    """
    if found.replies:
        return
    if found.held:
        raise DmReplyError(f"Not recorded: {_WHY[found.held[-1][1]].format(name=name)}.")
    raise DmReplyError(
        f"No stored reply of {node.display} states what it runs.",
        hint=f"`mesh dm import {node.hex} ver FILE` stores one you got in the phone app.",
    )

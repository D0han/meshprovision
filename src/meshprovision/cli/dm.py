"""``mesh dm`` group -- ``import``, ``show``, ``fixture`` (and the commands added to it).

A node running the nightly fork answers admin commands (``!ver``, ``!ota``,
``!directs``, ``!help``) sent to it as a private message. ``import`` keeps
such an answer, pasted from the phone app, ``show`` prints the ones kept and
``fixture`` writes a copy without ids and known names.

Everything here is offline: these commands send nothing, receive nothing
and connect to no device. Those that can are in their own modules, which
:mod:`meshprovision.cli.main` adds to the group: ``listen`` only receives
(:mod:`meshprovision.cli.dm_listen`), and ``ask``, ``seed``, ``seed-stop``
and ``install`` plan a command and, with ``--transmit``, send it
(:mod:`meshprovision.cli.dm_ask`, :mod:`meshprovision.cli.dm_seed`,
:mod:`meshprovision.cli.dm_install`). ``import --record``
and ``ask --record``, which uses the same code here, write to the database, the others
only to the reply store in the cache directory (:mod:`meshprovision.dm.store`), the
note of a transfer that a stored reply says is over (:mod:`meshprovision.dm.seeds`),
and the file named (opening the database refreshes its known-good copy, as
every command does).
This module names no transport and no send API
(``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import contextlib
import difflib
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NamedTuple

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
from meshprovision.cli.dm_next import next_after_import, next_after_show
from meshprovision.cli.dm_seed_log import note_finish
from meshprovision.cli.help_format import MeshGroup, examples
from meshprovision.cli.streams import print_operator_line
from meshprovision.db.fleets import require_active_node
from meshprovision.dm.anonymise import anonymise
from meshprovision.dm.parse import DmCommand, device_facts, parse_reply
from meshprovision.dm.store import MAX_REPLY_SIZE, REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import DmReplyError
from meshprovision.termsafe import json_dumps_safe, terminal_safe

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from meshprovision.cli.common import CliContext
    from meshprovision.cli.db_discard import DiscardedContent
    from meshprovision.dm.parse import ParsedReply
    from meshprovision.dm.store import StoredReply
    from meshprovision.nodeid import NodeId

__all__ = ["dm", "dm_fixture", "dm_import", "dm_show"]

_FIXTURE_VERSION: Final[int] = 1

_IMPORTABLE: Final[tuple[DmCommand, ...]] = (
    DmCommand.VER,
    DmCommand.HELP,
    DmCommand.OTA,
    DmCommand.DIRECTS,
    DmCommand.SEED,
    DmCommand.SEED_STOP,
    DmCommand.INSTALL,
)
"""The commands whose answers can be pasted."""

_json_option = click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)

_yes_option = click.option(
    "-y",
    "--yes",
    is_flag=True,
    default=False,
    help="With --record: assume yes to the confirmation.",
)


class _CommandType(click.Choice[str]):
    """One of the known commands, also as it is sent, with its leading ``!``."""

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> str:
        """Drop the ``!`` and match the rest, capitals or not; name the closest for a typo."""
        typed = str(value).removeprefix("!")
        try:
            return super().convert(typed, param, ctx)
        except click.BadParameter as exc:
            close = difflib.get_close_matches(typed.lower(), [str(c) for c in self.choices], n=1)
            if close:
                message = f"{exc.message} Did you mean {close[0]!r}?"
                raise click.BadParameter(message, ctx=ctx, param=param) from None
            raise


@click.group(name="dm", cls=MeshGroup, context_settings=CONTEXT_SETTINGS)
def dm() -> None:
    """Keep and read a node's replies to admin commands sent as private messages.

    Only --transmit sends anything: one command, over the radio of a gateway
    node of yours. ask changes nothing on the node; seed makes it send the
    firmware image it holds to a neighbour, for hours to days, and seed-stop
    ends that; install makes it install an image it received, and reboot.
    --dry-run estimates what a command would cost and whether it would
    be allowed, and listen only receives.
    """


def _store(ctx: CliContext, *, create: bool) -> ReplyStore:
    """Return the reply store in the cache directory, once that passed the trust check."""
    return ReplyStore(ctx.trusted_cache_dir(create=create) / REPLIES_DIRNAME)


def _read_reply(file: Path) -> str:
    """Read the pasted text, from a file or, for ``-``, from STDIN.

    Bytes that are no UTF-8 are kept as lone surrogates, so none is lost.

    Raises:
        DmReplyError: If it cannot be read, or is too long to be a reply.
    """
    try:
        if str(file) == "-":
            if sys.stdin is None:
                raise DmReplyError("STDIN is closed, so there is no reply to read.")
            raw = sys.stdin.buffer.read(MAX_REPLY_SIZE + 1)
        else:
            with file.open("rb") as handle:
                raw = handle.read(MAX_REPLY_SIZE + 1)
    except OSError as exc:
        raise DmReplyError(f"Cannot read {file}: {exc.strerror or exc}") from exc
    if len(raw) > MAX_REPLY_SIZE:
        raise DmReplyError(f"{file} is longer than {MAX_REPLY_SIZE} bytes, so it is no reply.")
    return raw.decode("utf-8-sig", "surrogateescape")


def _print_raw(ctx: CliContext, line: str) -> None:
    """Print one line of a reply as it came, indented and with its controls escaped.

    Not ``ctx.info``, which completes the ``mesh`` commands named in our own
    messages: this is somebody else's text.
    """
    print_operator_line(
        ctx.err, f"    {terminal_safe(line)}", markup=False, highlight=False, soft_wrap=True
    )


def _print_parsed(ctx: CliContext, parsed: ParsedReply) -> None:
    """Print what was read out of a reply, the neighbours by their number only."""
    if parsed.parser is None:
        ctx.info("  format not known; the text is kept as it is")
        return
    ctx.info(f"  read as {parsed.parser}:")
    for name, value in parsed.fields.items():
        _print_raw(ctx, f"{name}: {_field_text(value)}")
    for line in parsed.unparsed:
        _print_raw(ctx, f"not read: {line}")


def _field_text(value: object) -> str:
    """Render one field: the text above it already shows each neighbour."""
    if not isinstance(value, list):
        return str(value)
    if any(isinstance(item, dict) for item in value):
        return f"{len(value)} listed"
    return ", ".join(map(str, value))


@dm.command(
    name="import",
    epilog=examples(
        "mesh dm import deadbe01 ver reply.txt --record",
        "mesh dm import deadbe01 ota -",
    ),
)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@click.argument(
    "command",
    metavar="COMMAND",
    type=_CommandType([item.value for item in _IMPORTABLE], case_sensitive=False),
)
@click.argument("file", type=click.Path(path_type=Path, allow_dash=True))
@click.option(
    "--record",
    is_flag=True,
    default=False,
    help=(
        "Also write the firmware version, build and bootloader version that a ver reply "
        "states to the node's row in the database."
    ),
)
@_yes_option
@discard_extra_content_option
@_json_option
@pass_cli
@handle_cli_errors
def dm_import(
    ctx: CliContext,
    *,
    node_id: NodeId,
    command: str,
    file: Path,
    record: bool,
    yes: bool,
    discard_extra_content: bool,
    json_output: bool,
) -> None:
    """Store a reply you received in the phone app.

    NODE is the node that sent it, COMMAND what you had asked it (ver, help,
    ota, directs, seed, seed-stop or install) and FILE the text of its reply,
    - to read it from STDIN.
    If the reply came as several messages, put them all in FILE, in any
    order. Leave out what the app adds, such as names and times.

    Offline: it sends nothing. Text in a format mesh does not know is
    stored too, and is no error.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node that sent the reply.
        command: The command it answers.
        file: The file with its text, or ``-``.
        record: Whether to write the device facts to the database, from
            ``--record``.
        yes: Whether to assume yes to the confirmation, from ``-y``/``--yes``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        click.UsageError: If ``--record`` is given for another command than
            ver, or an option of ``--record`` without it.
        DmReplyError: If the text cannot be read, is empty or is too long
            (exit code 2).
        CacheError: If it cannot be stored (exit code 3).
        NodeNotFoundError: With ``--record``, if the node has no row (exit
            code 3).
        NodeArchivedError: With ``--record``, if it is archived (exit code 5).
        click.Abort: If the operator declines the confirmation prompt.
    """
    asked = DmCommand(command)
    _require_record_use(asked, record=record, needs_record=yes or discard_extra_content)
    text = _read_reply(file)
    stored = _store(ctx, create=True).add(node_id, asked, [text])
    note_finish(ctx, ctx.trusted_cache_dir(create=True), stored)
    parsed = parse_reply(asked, stored.parts)
    ctx.success(f"Stored as {stored.id}.")
    _print_parsed(ctx, parsed)

    recorded = _Recorded()
    if record:
        recorded = _record_reply(
            ctx.with_assume_yes(yes), node_id, parsed, discard_extra_content=discard_extra_content
        )
    if json_output:
        echo_json(
            {
                "id": stored.id,
                "node_id": node_id.hex,
                "command": asked.value,
                "parsed": parsed.to_json_dict(),
                **recorded.to_json_dict(),
            }
        )
    next_after_import(
        ctx,
        ctx.trusted_cache_dir(create=False),
        stored,
        recorded=record,
        from_stdin=str(file) == "-",
        json_output=json_output,
    )


class _Recorded(NamedTuple):
    """What ``--record`` did.

    Attributes:
        facts: What the reply states, empty when nothing was recorded.
        changed: The columns that changed.
        discarded: What ``--discard-extra-content`` let go.
    """

    facts: Mapping[str, str] = {}
    changed: tuple[str, ...] = ()
    discarded: DiscardedContent | None = None

    def to_json_dict(self) -> dict[str, object]:
        """Render it for ``--json``."""
        return {
            "recorded": dict(self.facts) or None,
            "changed": list(self.changed),
            "discarded_extra_content": discarded_json(self.discarded),
        }


def _require_record_use(command: DmCommand, *, record: bool, needs_record: bool) -> None:
    """Refuse ``--record`` for another command than ver, and its options without it.

    Raises:
        click.UsageError: If so.
    """
    if record and command is not DmCommand.VER:
        raise click.UsageError("--record needs a reply to ver: no other states these facts.")
    if needs_record and not record:
        raise click.UsageError(f"--yes and {DISCARD_FLAG} only apply with --record.")


def _record_reply(
    ctx: CliContext, node: NodeId, parsed: ParsedReply, *, discard_extra_content: bool
) -> _Recorded:
    """Write what a ver reply states to the node's row; warn when it is none mesh can read."""
    facts = device_facts(parsed)
    if not facts:
        ctx.warn("Nothing recorded: this is no ver reply in a format mesh knows.")
        return _Recorded()
    changed, discarded = _record(ctx, node, facts, discard_extra_content=discard_extra_content)
    return _Recorded(facts, changed, discarded)


def _record(
    ctx: CliContext, node: NodeId, facts: Mapping[str, str], *, discard_extra_content: bool
) -> tuple[tuple[str, ...], DiscardedContent | None]:
    """Write the facts a reply states to the node's row; its other cells stay.

    Like ``mesh fleet set`` it leaves ``last_updated_ts`` alone: nobody read
    the device's settings.

    Returns:
        The columns that changed, and what ``--discard-extra-content`` let go.
    """
    with ctx.open_database(for_write=True, discard_extra_content=discard_extra_content) as db:
        before = require_active_node(db.nodes, node)
        row = before.to_row()
        changed = tuple(name for name, value in facts.items() if row[name] != value)
        if not changed:
            ctx.info(f"The database already has these facts of {node.display}.")
            return (), db.discarded
        for name in changed:
            ctx.info(f"  {name}: {terminal_safe(row[name]) or '(empty)'} -> {facts[name]}")
        after = before.with_updates(**facts)
        if before.lora_ota is not after.lora_ota:
            ctx.info(
                f"  lora_ota: {before.lora_ota or '(empty)'} -> {after.lora_ota or '(empty)'} "
                "(follows from build_env)"
            )
        if not ctx.confirm(f"Record this on {node.display}?", default=False):
            raise click.Abort()
        db.nodes.upsert(after, touch=False)
        db.db.save()
    ctx.success(f"Recorded {', '.join(changed)} on {node.display}.")
    return changed, db.discarded


@dm.command(
    name="show",
    epilog=examples(
        "mesh dm show deadbe01",
    ),
)
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@_json_option
@pass_cli
@handle_cli_errors
def dm_show(ctx: CliContext, *, node_id: NodeId, json_output: bool) -> None:
    """Show the stored replies of a node, the oldest first.

    Each with its id, the lines as they came, and what mesh reads out of
    them. Reads only the cache directory.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node.
        json_output: Whether to emit JSON, from ``--json``.
    """
    found = _store(ctx, create=False).of_node(node_id)
    if found.unusable:
        ctx.warn(
            f"{found.unusable} stored reply file(s) of {node_id.display} cannot be read "
            "and are not shown."
        )
    if json_output:
        echo_json(
            {
                "node_id": node_id.hex,
                "replies": [_reply_json(reply) for reply in found.replies],
                "unusable": found.unusable,
            }
        )
        return
    if not found.replies:
        ctx.info(f"No stored replies of {node_id.display}.")
    for reply in found.replies:
        asked = "(unsolicited)" if reply.command is None else reply.command.text
        ctx.info(f"{reply.id}: {asked}, stored {reply.stored_at:%Y-%m-%d %H:%M:%S} UTC")
        _print_parts(ctx, reply.parts)
        _print_parsed(ctx, parse_reply(reply.command, reply.parts))
    ctx.require_report_written()
    next_after_show(ctx, ctx.trusted_cache_dir(create=False), node_id, found.replies)


def _print_parts(ctx: CliContext, parts: Sequence[str]) -> None:
    """Print the raw text of a reply, line by line."""
    for part in parts:
        for line in part.removesuffix("\n").split("\n"):
            _print_raw(ctx, line.removesuffix("\r"))


def _reply_json(reply: StoredReply) -> dict[str, object]:
    """Render one stored reply for ``--json``."""
    return {
        "id": reply.id,
        "command": None if reply.command is None else reply.command.value,
        "stored_at": reply.stored_at.isoformat(),
        "parts": list(reply.parts),
        "parsed": parse_reply(reply.command, reply.parts).to_json_dict(),
    }


@dm.command(name="fixture")
@click.argument("reply_id", metavar="ID")
@click.option(
    "--out",
    type=click.Path(path_type=Path),
    required=True,
    help="The file to create. An existing one is never replaced.",
)
@pass_cli
@handle_cli_errors
def dm_fixture(ctx: CliContext, *, reply_id: str, out: Path) -> None:
    """Write a copy of a stored reply without node ids and known names.

    ID is the one mesh dm show prints. Node ids become deadbe01, deadbe02
    and so on; names in the database, and every word in a line with a node
    id, become N01, N02 and so on; text that looks like a key becomes [key].
    Anything else stays, also a name the database does not have, so read the
    result before you share it.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        reply_id: The reply's id.
        out: The file to create, from ``--out``.

    Raises:
        DmReplyError: If no reply has that id, or the file exists or cannot
            be created (exit code 2).
    """
    reply = _store(ctx, create=False).find(reply_id)
    if reply is None:
        raise DmReplyError(
            f"No stored reply has the id {reply_id!r}.",
            hint="`mesh dm show NODE` prints the ids of a node's replies.",
        )
    with ctx.open_database() as db:
        records = db.nodes.all()
    parts = anonymise(
        reply.parts,
        node=reply.node,
        names=[name for record in records for name in (record.short_name, record.long_name)],
        known=[record.node for record in records],
    )
    document = {
        "version": _FIXTURE_VERSION,
        "command": None if reply.command is None else reply.command.value,
        "parser": parse_reply(reply.command, parts).parser,
        "parts": list(parts),
    }
    _create_file(out, json_dumps_safe(document, indent=2) + "\n")
    ctx.success(f"Wrote {out}:")
    _print_parts(ctx, parts)
    ctx.warn(
        "Read it before you share it: ids, the words beside them, the names mesh knows and "
        "text that looks like a key were replaced. Other names, places, messages or keys "
        "may still be there."
    )
    ctx.require_report_written()


def _create_file(path: Path, text: str) -> None:
    """Create an owner-only file; one that is there, or a link, is never touched.

    Raises:
        DmReplyError: If it exists or cannot be written; a file written in
            part is removed.
    """
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError as exc:
        raise DmReplyError(f"{path} already exists.", hint="Name a new file.") from exc
    except OSError as exc:
        raise DmReplyError(f"Cannot write {path}: {exc.strerror or exc}") from exc
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
    except OSError as exc:
        with contextlib.suppress(OSError):
            path.unlink()
        raise DmReplyError(f"Cannot write {path}: {exc.strerror or exc}") from exc

"""``mesh dm`` group -- ``ask``, ``import``, ``show``, ``fixture`` (and ``listen``).

A node running the nightly fork answers admin commands (``!ver``, ``!ota``,
``!directs``, ``!help``) sent to it as a private message. ``import`` keeps
such an answer, pasted from the phone app, ``show`` prints the ones kept and
``fixture`` writes a copy without ids and known names. ``ask --dry-run``
works out what sending a command would cost and whether it would be allowed.

Everything here is offline: these commands send nothing, receive nothing
and connect to no device. The one that does connect, and only receives, is
``listen`` (:mod:`meshprovision.cli.dm_listen`), which
:mod:`meshprovision.cli.main` adds to the group. ``import --record`` writes to the database, the
others only to the reply store in the cache directory
(:mod:`meshprovision.dm.store`) and the file named; ``ask`` to neither (opening
the database refreshes its known-good copy, as every command does).
This module names no transport and no send API
(``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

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
from meshprovision.cli.help_format import MeshGroup
from meshprovision.cli.remote_facts import air_util_tx, destination_facts, gateway_facts
from meshprovision.cli.streams import print_operator_line
from meshprovision.db.fleets import require_active_node
from meshprovision.dm.airtime import read_journal
from meshprovision.dm.anonymise import anonymise
from meshprovision.dm.parse import DmCommand, device_facts, parse_reply
from meshprovision.dm.store import MAX_REPLY_SIZE, REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import DmReplyError, ExitCode, SettingsError
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.remote.dm_plan import DmInputs, plan_dm
from meshprovision.remote.dm_render import dm_plan_to_json, render_dm_text
from meshprovision.termsafe import json_dumps_safe, terminal_safe

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from meshprovision.cli.common import CliContext
    from meshprovision.cli.db_discard import DiscardedContent
    from meshprovision.dm.parse import ParsedReply
    from meshprovision.dm.store import StoredReply
    from meshprovision.nodeid import NodeId

__all__ = ["dm", "dm_ask", "dm_fixture", "dm_import", "dm_show"]

_FIXTURE_VERSION: Final[int] = 1

_json_option = click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)


class _CommandType(click.Choice[str]):
    """One of the known commands, also as it is sent, with its leading ``!``."""

    def convert(self, value: Any, param: click.Parameter | None, ctx: click.Context | None) -> str:
        """Drop the ``!`` and match the rest, capitals or not."""
        return super().convert(str(value).removeprefix("!"), param, ctx)


@click.group(name="dm", cls=MeshGroup, context_settings=CONTEXT_SETTINGS)
def dm() -> None:
    """Keep and read a node's replies to admin commands sent as private messages.

    This version of mesh sends no command itself: ask --dry-run only
    estimates what one would cost and whether it would be allowed, and
    listen only receives.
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


@dm.command(name="ask")
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@click.argument(
    "command", metavar="COMMAND", type=_CommandType(list(DmCommand), case_sensitive=False)
)
@click.option(
    "--gateway",
    callback=node_id_callback,
    required=True,
    metavar="NODE",
    help=(
        "The database node whose radio would send the command: checks that NODE's recorded "
        "admin keys include its key. Nothing connects to it."
    ),
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Estimate only. Nothing is sent. Required in this version.",
)
@click.option(
    "--transmit",
    is_flag=True,
    default=False,
    help="Send the command. Not available in this version.",
)
@_json_option
@pass_cli
@handle_cli_errors
def dm_ask(
    ctx: CliContext,
    *,
    node_id: NodeId,
    command: str,
    gateway: NodeId,
    dry_run: bool,
    transmit: bool,
    json_output: bool,
) -> None:
    """Estimate what asking NODE a command would cost; nothing is sent.

    COMMAND is ver, help, ota or directs. Works out from the template, the
    database, the local health history and the airtime journal whether the
    command would be allowed and what it would cost each relay on the way,
    which are often other people's nodes: over all commands of an hour, at
    most 36 s of airtime (a policy of this tool, not a legal limit).

    The figures are a planning estimate, not a measurement. Exit code 5 when
    a rule refuses the command.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        node_id: The node to ask.
        command: The command.
        gateway: The node whose radio would send it, from ``--gateway``.
        dry_run: Estimate only, from ``--dry-run``; required.
        transmit: Send it, from ``--transmit``; refused in this version.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        SettingsError: With ``--transmit``, or without ``--dry-run`` (exit
            code 2), before anything is read.
        SystemExit: With exit code 5 when an offline rule refuses it.
    """
    if transmit:
        raise SettingsError(
            "--transmit is not available in this version, which sends no command.",
            hint="Use --dry-run for the estimate, and send the command from the phone app.",
        )
    if not dry_run:
        raise SettingsError(
            "mesh dm ask needs --dry-run: this version only estimates, and sends nothing.",
            hint=(
                f"`mesh dm ask {node_id.hex} {command} --gateway {gateway.hex} --dry-run` "
                "prints the estimate."
            ),
        )
    lora = ctx.load_template().lora
    with ctx.open_database() as db:
        record = db.nodes.find(node_id)
        gateway_record = db.nodes.find(gateway)
        public_keys = db.keys.public_key_map()
    cache_dir = ctx.trusted_cache_dir(create=False)
    now = time.time()
    reading = air_util_tx(HistoryStore(cache_dir / HISTORY_DIRNAME).load(node_id), now=now)
    plan = plan_dm(
        DmInputs(
            destination=destination_facts(node_id, record, public_keys, reading),
            gateway=gateway_facts(gateway, gateway_record, public_keys),
            region=lora.region,
            preset=lora.modem_preset if lora.use_preset else None,
            hop_limit=lora.hop_limit,
            override_duty_cycle=lora.override_duty_cycle,
            command=DmCommand(command),
            build_env="" if record is None else record.build_env,
            journal=read_journal(cache_dir),
            now=now,
        )
    )
    if json_output:
        echo_json(dm_plan_to_json(plan))
    else:
        ctx.print_out(render_dm_text(plan))
    if plan.refusals:
        raise SystemExit(int(ExitCode.PROVISIONING))


@dm.command(name="import")
@click.argument("node_id", metavar="NODE", callback=node_id_callback)
@click.argument(
    "command", metavar="COMMAND", type=_CommandType(list(DmCommand), case_sensitive=False)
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
@click.option(
    "-y",
    "--yes",
    is_flag=True,
    default=False,
    help="With --record: assume yes to the confirmation.",
)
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
    ota or directs) and FILE the text of its reply, - to read it from STDIN.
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
    if record and asked is not DmCommand.VER:
        raise click.UsageError("--record needs a reply to ver: no other states these facts.")
    if not record and (yes or discard_extra_content):
        raise click.UsageError(f"--yes and {DISCARD_FLAG} only apply with --record.")
    text = _read_reply(file)
    stored = _store(ctx, create=True).add(node_id, asked, [text])
    parsed = parse_reply(asked, stored.parts)
    ctx.success(f"Stored as {stored.id}.")
    _print_parsed(ctx, parsed)

    facts = device_facts(parsed) if record else {}
    changed: tuple[str, ...] = ()
    discarded = None
    if facts:
        changed, discarded = _record(
            ctx.with_assume_yes(yes), node_id, facts, discard_extra_content=discard_extra_content
        )
    elif record:
        ctx.warn("Nothing recorded: this is no ver reply in a format mesh knows.")
    if json_output:
        echo_json(
            {
                "id": stored.id,
                "node_id": node_id.hex,
                "command": asked.value,
                "parsed": parsed.to_json_dict(),
                "recorded": facts or None,
                "changed": list(changed),
                "discarded_extra_content": discarded_json(discarded),
            }
        )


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
        if not ctx.confirm(f"Record this on {node.display}?", default=False):
            raise click.Abort()
        db.nodes.upsert(before.with_updates(**facts), touch=False)
        db.db.save()
    ctx.success(f"Recorded {', '.join(changed)} on {node.display}.")
    return changed, db.discarded


@dm.command(name="show")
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
        asked = "(unsolicited)" if reply.command is None else f"!{reply.command}"
        ctx.info(f"{reply.id}: {asked}, stored {reply.stored_at:%Y-%m-%d %H:%M:%S} UTC")
        _print_parts(ctx, reply.parts)
        _print_parsed(ctx, parse_reply(reply.command, reply.parts))
    ctx.require_report_written()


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

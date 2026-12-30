"""``mesh db learned``: what mesh wrote to the database by itself (part of ``mesh db``).

Shows the journal of :mod:`meshprovision.learn.journal`, offline: no device, no website, and no
file is changed. The database is only read for ``--differs``, to leave out what it has by now.
Registered in :mod:`meshprovision.cli.db_cmd`.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from typing import TYPE_CHECKING

import click

from meshprovision.cli.common import CONTEXT_SETTINGS, echo_json, handle_cli_errors, pass_cli
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.recording import LABELS, exactness, said_text
from meshprovision.learn.decide import KEY_COLUMN, Change, Skip
from meshprovision.learn.journal import EntryKind, database_name, open_differences, read_entries
from meshprovision.learn.sources import compared_cell
from meshprovision.status.timefmt import isoformat_z
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from collections.abc import Sequence

    from meshprovision.cli.common import CliContext
    from meshprovision.db.nodes import NodeRecord
    from meshprovision.learn.journal import Entry

__all__ = ["db_learned"]

_WHY = {
    Skip.DIRECT_IS_NEWER: "the node itself answered later",
    Skip.NOT_DATED: "the source does not say from when that is",
    Skip.MODEL_IS_RECORDED: "a source that only heard the node never replaces a recorded model",
    Skip.CHANGED_SINCE: "the database had the same and was changed since",
    Skip.IMAGE_IN_DOUBT: "the node holds that image as installed, which does not show what runs",
    Skip.WRONG_KEY: "the node was last heard with another key than the recorded one",
}


def _since_callback(
    _ctx: click.Context, _param: click.Parameter, value: str | None
) -> datetime | None:
    """Parse ``--since``: a date is the start of that day here, a time without a zone local."""
    if value is None:
        return None
    try:
        parsed = (
            datetime.combine(date.fromisoformat(value), time())
            if len(value) == len("2026-12-28")
            else datetime.fromisoformat(value)
        )
        return parsed.astimezone(UTC)
    except (ValueError, OverflowError) as exc:
        raise click.BadParameter(
            f"{value!r} is no date such as 2026-12-28 or 2026-12-28T14:30."
        ) from exc


@click.command(
    name="learned",
    cls=MeshCommand,
    epilog=examples("mesh db learned --since 2026-12-01", "mesh db learned --differs"),
    context_settings=CONTEXT_SETTINGS,
)
@click.option(
    "--since",
    callback=_since_callback,
    metavar="DATE",
    help="Only what was noted from this day (or time) on, in local time.",
)
@click.option(
    "--differs",
    is_flag=True,
    default=False,
    help=(
        "Instead list what the sources say otherwise than the database and mesh does not write: "
        "names, role, region, LoRaOTA, and values it left out."
    ),
)
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of text."
)
@pass_cli
@handle_cli_errors
def db_learned(
    ctx: CliContext, *, since: datetime | None, differs: bool, json_output: bool
) -> None:
    """Show what mesh changed in the database by itself, the oldest first.

    mesh status, health and network take over a newer firmware version, or a
    hardware model where none is recorded, from loranet.pl and lorastats.pl,
    mesh db scan what a connected node says of itself and has heard,
    and mesh dm what a node answers. mesh probe, which you run to ask one node,
    takes over all it answers. Each change is noted with its time and source, in the
    cache directory; only the newest 256 to 512 KB are kept.

    Offline and read-only: it asks nothing and changes no file.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        since: The earliest time to show, from ``--since``.
        differs: Whether to show what is only reported, from ``--differs``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        DbError: With ``--differs``, if the database cannot be read (exit code 4).
    """
    entries = read_entries(ctx.trusted_cache_dir(create=False), database_name(ctx.settings.db_path))
    if differs:
        chosen = _still_differing(ctx, entries)
    else:
        chosen = [entry for entry in entries if entry.kind is EntryKind.RECORDED]
    chosen = [entry for entry in chosen if since is None or entry.at >= since]
    if json_output:
        echo_json({"differs" if differs else "recorded": [_json(entry) for entry in chosen]})
        return
    now = datetime.now(tz=UTC)
    for entry in chosen:
        ctx.info(_line(entry, now))
    if not chosen:
        what = "No difference is noted" if differs else "mesh changed nothing by itself"
        ctx.info(f"{what}{'' if since is None else ' since then'}, by the journal.")
    ctx.require_report_written()


def _still_differing(ctx: CliContext, entries: Sequence[Entry]) -> list[Entry]:
    """Return the differences that the database does not have settled by now."""
    with ctx.open_database(refresh_copy=False) as db:
        rows = {row.node_id: row for row in db.nodes.all() if not row.is_archived}
    return [
        entry
        for entry in open_differences(entries).values()
        if entry.node in rows and _still_has(rows[entry.node], entry)
    ]


def _still_has(row: NodeRecord, entry: Entry) -> bool:
    """Whether a row is as it was when a difference was noted."""
    updated = row.last_updated_ts
    if entry.column == KEY_COLUMN and updated is not None and updated > entry.observed_at:
        return False  # the reference stays when the key behind it is read anew
    return compared_cell(row, entry.column) == entry.before


def _line(entry: Entry, now: datetime) -> str:
    """Render one line of the journal."""
    at = entry.at.astimezone().strftime("%Y-%m-%d %H:%M")
    before, after = terminal_safe(entry.before) or "(empty)", exactness(entry.column, entry.after)
    said = said_text(entry.source, entry.observed_at, entry.proof, now)
    what = f"{at}  {terminal_safe(entry.name)} ({entry.node}) {LABELS[entry.column]}"
    if entry.kind is EntryKind.RECORDED:
        is_older = Change(entry.column, entry.before, entry.after).is_older
        return f"{what} {before} -> {after} ({said}){' (older than before)' if is_older else ''}"
    if entry.column == KEY_COLUMN:
        return f"{what}: it was heard with {after} than the recorded one ({said})"
    why = "" if entry.reason is None else f"; {_WHY.get(entry.reason, entry.reason.value)}"
    return f"{what}: the database has {before}, but {after} was seen ({said}){why}"


def _json(entry: Entry) -> dict[str, object]:
    document: dict[str, object] = {
        "at": isoformat_z(entry.at),
        "node_id": entry.node,
        "name": entry.name,
        "column": entry.column,
        "before": entry.before,
        "after": entry.after,
        "source": entry.source,
        "observed_at": isoformat_z(entry.observed_at),
    }
    if entry.kind is EntryKind.DIFFERS:
        document["reason"] = None if entry.reason is None else entry.reason.value
    else:
        document["proof"] = entry.proof or None
    return document

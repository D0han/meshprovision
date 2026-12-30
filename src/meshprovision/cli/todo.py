"""``mesh next`` -- what to do now, over the whole setup.

Offline and read-only: it goes by the files that are there, asks no node and no website, and
writes nothing. So it always says how old what it goes by is. What it reads is in
:mod:`meshprovision.cli.todo_facts`, the wording and the order in :mod:`meshprovision.todo`.
Names no transport and no send API (``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import shlex
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import click

from meshprovision.cli.command_text import mesh_command
from meshprovision.cli.common import CONTEXT_SETTINGS, echo_json, handle_cli_errors, pass_cli
from meshprovision.cli.fleet_views import fleet_filter_option, fleet_text
from meshprovision.cli.help_format import MeshCommand, examples
from meshprovision.cli.node_words import named_line
from meshprovision.cli.todo_facts import OLD_SECONDS, find_todos
from meshprovision.dm.estimate import span_text
from meshprovision.todo import MAX_SHOWN, shown

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.cli.todo_facts import Findings, Stored

__all__ = ["next_command"]


@click.command(
    name="next",
    cls=MeshCommand,
    epilog=examples("mesh next", "mesh next --fleet hills --all"),
    context_settings=CONTEXT_SETTINGS,
)
@click.option(
    "--all",
    "show_all",
    is_flag=True,
    default=False,
    help=f"List every item, not only the {MAX_SHOWN} most urgent.",
)
@fleet_filter_option(
    help_text="Only what is about the active nodes of this fleet, or the setup (repeatable)."
)
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON, with every item."
)
@pass_cli
@handle_cli_errors
def next_command(
    ctx: CliContext, *, show_all: bool, fleets: tuple[str, ...], json_output: bool
) -> None:
    """Show what to do now, the most urgent first, each with its command.

    Goes by what is stored here only: the setup files, the database, the
    answers and notes of mesh dm, and the history of mesh health. It asks no
    node and no website and writes nothing, so what changed since is not
    seen. mesh health refreshes when your nodes were last heard, and mesh
    dm ask what one of them says.

    Exit code 0, also with things to do. When the template, fleets.yaml or
    the database does not load, the code is that of the error.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        show_all: Whether to list every item, from ``--all``.
        fleets: The fleets to look at, from ``--fleet``; empty means all.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        SettingsError: If ``--fleet`` names a fleet that is not known.
        SystemExit: With the error's exit code when a file of the setup does not load.
    """
    now = time.time()
    found = find_todos(ctx, only=fleets, now=now)
    if json_output:
        echo_json(_document(found, now))
    else:
        _print(ctx, found, now, show_all=show_all, fleets=fleets)
        ctx.require_report_written()
    if found.broken:
        raise SystemExit(found.broken)


def _print(
    ctx: CliContext, found: Findings, now: float, *, show_all: bool, fleets: tuple[str, ...]
) -> None:
    about = f" for {fleet_text(fleets)}" if fleets else ""
    if found.is_partial:
        ctx.info(f"What to do now{about}, by the files that are here; no node was asked:")
    else:
        ctx.info(f"What to do now{about}, by what is stored here; no node was asked.")
        ctx.info(f"  {_stored_text(found.stored, now)}")
        if found.stored.has_nodes:
            ctx.info(
                "  To refresh that: `mesh health` (from the web), or "
                "`mesh dm ask NODE ota --gateway GW --transmit` (over the radio)."
            )
    listed, more = shown(found.items, show_all=show_all)
    if not listed:
        ctx.info(_nothing_text(found.stored, now, about))
    for number, item in enumerate(listed, start=1):
        ctx.info(f"{number}. {item.text}")
        if item.command:
            ctx.info(f"      {_line(named_line(item.command, found.records))}")
    if more:
        words = ["next", *(word for name in fleets for word in ("--fleet", name)), "--all"]
        ctx.info(f"and {more} more (`{mesh_command(shlex.join(words))}`)")
    if found.is_partial:
        ctx.info("What else there is to do shows once that is done.")


def _nothing_text(stored: Stored, now: float, about: str) -> str:
    """Say that there is nothing to do, and by how old facts when none of them is new."""
    known = (stored.answer_at, stored.health_at, stored.database_at)
    age = now - max((at for at in known if at is not None), default=now)
    if age <= OLD_SECONDS:
        return f"Nothing to do{about}."
    return (
        f"Nothing to do{about} by what is stored here, but the newest of that is {span_text(age)} "
        "old. What changed since is not seen: refresh it first."
    )


def _line(command: str) -> str:
    """Return a command with the file options of this run."""
    return mesh_command(command.removeprefix("mesh "))


def _stored_text(stored: Stored, now: float) -> str:
    def ago(at: float) -> str:
        return f"{span_text(max(0.0, now - at))} ago"

    answer = (
        "no answer of a node is stored"
        if stored.answer_at is None
        else f"newest answer of a node {ago(stored.answer_at)} ({stored.answer_node})"
    )
    health = (
        "no health history"
        if stored.health_at is None
        else f"health history {ago(stored.health_at)}"
    )
    database = "" if stored.database_at is None else f"; database changed {ago(stored.database_at)}"
    return f"Stored: {answer}; {health}{database}."


def _iso(at: float | None) -> str | None:
    return None if at is None else datetime.fromtimestamp(at, tz=UTC).isoformat()


def _document(found: Findings, now: float) -> dict[str, object]:
    """Render everything for ``--json``."""
    stored = found.stored
    return {
        "generated_at": _iso(now),
        "stored": {
            "answer_at": _iso(stored.answer_at),
            "answer_node_id": stored.answer_node or None,
            "health_at": _iso(stored.health_at),
            "database_at": _iso(stored.database_at),
            "compared_at": _iso(stored.compared_at),
        },
        "setup_loads": not found.broken,
        "partial": found.is_partial,
        "items": [
            {
                "kind": item.kind.value,
                "node_id": item.node or None,
                "target_id": item.target or None,
                "text": item.text,
                "command": _line(item.command) if item.command else None,
                "blocked_by": list(item.blocked_by),
            }
            for item in found.items
        ],
    }

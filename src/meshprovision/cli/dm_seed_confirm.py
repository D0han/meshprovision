"""The question ``mesh dm seed --transmit`` asks before anything is opened.

It makes a node transmit for hours to days, so it takes a person at a terminal who types the
name of the receiving node. Nothing else answers: there is no ``--yes``, ``assume_yes`` is not
looked at, and ``--interactive`` does not make a pipe a terminal.
:func:`~meshprovision.cli.dm_ask.run_command` asks it for every ``seed`` it is given, so no
command can leave it out.
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Final

import click

from meshprovision.errors import NonInteractiveError
from meshprovision.remote.plan_types import DmNoteCode

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.remote.dm_plan import DmPlan

__all__ = ["confirm_seed"]

_SHOWN: Final[tuple[DmNoteCode, ...]] = (DmNoteCode.SEED_AIRTIME, DmNoteCode.TARGET_IS_GATEWAY)
"""The notes of the plan to read before answering."""


def _has_terminal(ctx: CliContext) -> bool:
    """Whether a person can read the question and type the answer."""
    if ctx.non_interactive or ctx.stderr_closed:
        return False
    try:
        return sys.stdin.isatty() and sys.stderr.isatty()
    except (AttributeError, OSError, ValueError):
        return False


def _answer_for(target: str, *, target_name: str, node_name: str) -> str:
    """Return what to type: the target's short name, or its id when that will not do.

    That is a name that is empty, has a character one cannot see or type (the database keeps
    U+FFFD in place of a control character), or is the sending node's name too.
    """
    name = target_name.strip()
    typeable = name.isprintable() and "\ufffd" not in name
    return name if name and typeable and name != node_name.strip() else target


def confirm_seed(ctx: CliContext, plan: DmPlan, *, node_name: str, target_name: str) -> None:
    """Return only when the operator typed the name of the receiving node.

    Args:
        ctx: The shared CLI context.
        plan: The plan, which nothing refuses.
        node_name: The recorded short name of the node that is to send the image it holds.
        target_name: The recorded short name of the one that is to receive it.

    Raises:
        NonInteractiveError: Without a terminal.
        click.Abort: On any other answer, or none.
    """
    answer = _answer_for(plan.seed_target, target_name=target_name, node_name=node_name)
    question = f"Type {answer} to start it, anything else to stop"
    if not _has_terminal(ctx):
        raise NonInteractiveError(
            "mesh dm seed asks a person to type the name of the receiving node, and this run "
            "has no terminal to ask on. Nothing was sent.",
            prompt=question,
            hint="Run it in a terminal. No option answers the question.",
        )
    ctx.warn(
        f"{plan.destination} ({node_name or 'no short name'}) is to send the firmware image it "
        f"holds to {plan.seed_target} ({target_name or 'no short name'}) over the radio."
    )
    for note in plan.notes:
        if note.code in _SHOWN:
            ctx.info(f"  {note.message}")
    ctx.require_report_written()
    typed = click.prompt(question, default="", show_default=False, err=True, type=str)
    if typed != answer:
        ctx.warn("That is not the name asked for: nothing was sent, and nothing was opened.")
        raise click.Abort()

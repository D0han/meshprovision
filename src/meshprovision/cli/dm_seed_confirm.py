"""The question ``mesh dm seed`` and ``install`` ask with ``--transmit``, before anything is opened.

``seed`` makes a node transmit for hours to days, and ``install`` makes one reboot into another
firmware, so each takes a person at a terminal who types the name of the node it happens to.
Nothing else answers: there is no ``--yes``, ``assume_yes`` is not
looked at, and ``--interactive`` does not make a pipe a terminal.
:func:`~meshprovision.cli.dm_ask.run_command` asks it for every such command it is given, so
none can leave it out.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import click

from meshprovision.cli.dm import _print_parts
from meshprovision.errors import NonInteractiveError
from meshprovision.remote.dm_install import ago
from meshprovision.remote.plan_types import DmNoteCode

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.remote.dm_plan import DmInputs, DmPlan

__all__ = ["confirm_install", "confirm_seed"]

_WARNINGS: Final[tuple[DmNoteCode, ...]] = (
    DmNoteCode.IMAGE_OLDER,
    DmNoteCode.TARGET_NOT_LISTED,
)
"""The notes of the plan shown as warnings before the question. None of them answers it."""

_SHOWN: Final[tuple[DmNoteCode, ...]] = (
    DmNoteCode.IMAGE_SAME,
    DmNoteCode.IMAGE_AGE_UNKNOWN,
    DmNoteCode.SEED_AIRTIME,
    DmNoteCode.TARGET_IS_GATEWAY,
    DmNoteCode.INSTALL_REBOOTS,
)
"""The notes of the plan to read before answering, besides the warnings."""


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
    U+FFFD in place of a control character), or is also the name of the other node of the
    command, ``node_name``.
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
    _require_terminal(ctx, question, "mesh dm seed asks a person to type the receiving node's name")
    ctx.warn(
        f"{plan.destination} ({node_name or 'no short name'}) is to send the firmware image it "
        f"holds to {plan.seed_target} ({target_name or 'no short name'}) over the radio."
    )
    _print_notes(ctx, plan)
    _require_typed(ctx, question, answer)


def confirm_install(
    ctx: CliContext, inputs: DmInputs, plan: DmPlan, *, node_name: str, gateway_name: str
) -> None:
    """Return only when the operator saw the node's last ``!ota`` answer and typed its name.

    Args:
        ctx: The shared CLI context.
        inputs: What the command was planned from, with that answer.
        plan: The plan, which nothing refuses.
        node_name: The recorded short name of the node that is to install its image.
        gateway_name: The recorded short name of the gateway.

    Raises:
        ValueError: Without that answer (a programming error: the plan refuses then).
        NonInteractiveError: Without a terminal.
        click.Abort: On any other answer, or none.
    """
    reply = None if inputs.install is None else inputs.install.reply
    if reply is None:
        raise ValueError("an install must have the node's answer to !ota")
    answer = _answer_for(plan.destination, target_name=node_name, node_name=gateway_name)
    question = f"Type {answer} to install it, anything else to stop"
    _require_terminal(ctx, question, "mesh dm install asks a person to type the node's name")
    ctx.warn(
        f"{plan.destination} ({node_name or 'no short name'}) is to install the firmware image "
        "it holds, and reboot."
    )
    stored = datetime.fromtimestamp(reply.stored_at, tz=UTC)
    ctx.info(
        f"  Its last answer to !ota, stored {ago(inputs.now - reply.stored_at)} "
        f"({stored:%Y-%m-%d %H:%M:%S} UTC):"
    )
    _print_parts(ctx, reply.parts)
    _print_notes(ctx, plan)
    _require_typed(ctx, question, answer)


def _require_terminal(ctx: CliContext, question: str, why: str) -> None:
    if not _has_terminal(ctx):
        raise NonInteractiveError(
            f"{why}, and this run has no terminal to ask on. Nothing was sent.",
            prompt=question,
            hint="Run it in a terminal. No option answers the question.",
        )


def _print_notes(ctx: CliContext, plan: DmPlan) -> None:
    for note in plan.notes:
        if note.code in _WARNINGS:
            ctx.warn(note.message)
        elif note.code in _SHOWN:
            ctx.info(f"  {note.message}")


def _require_typed(ctx: CliContext, question: str, answer: str) -> None:
    """Ask once, when everything above it could be shown."""
    ctx.require_report_written()
    typed = click.prompt(question, default="", show_default=False, err=True, type=str)
    if typed != answer:
        ctx.warn("That is not the name asked for: nothing was sent, and nothing was opened.")
        raise click.Abort()

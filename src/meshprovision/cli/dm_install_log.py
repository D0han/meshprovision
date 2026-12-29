"""Keeps the note of ``!install`` in step with what happened to the command, and reports it.

The counterpart of :mod:`meshprovision.cli.dm_seed_log`. The note is written before the command
is sent and taken back only when that certainly did not go out: a node that may be
rebooting is not asked a second time. mesh never connects again to see what became of it, and
says what to ask instead.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING

from meshprovision.db.locking import exclusive_lock
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.dm.ask import says_installing
from meshprovision.dm.installs import (
    INSTALLS_FILENAME,
    install_facts,
    read_installs,
    with_install,
    write_installs,
)
from meshprovision.dm.parse import DmCommand
from meshprovision.errors import DbError
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import InstallNote

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.dm.ask import Answer
    from meshprovision.remote.dm_plan import DmInputs, DmPlan

__all__ = ["InstallLog", "install_result", "report_install"]


def install_result(parts: Sequence[str]) -> str | None:
    """Return what the answer to ``!install`` says, for ``--json``.

    Args:
        parts: The text of the answer, one item per message.

    Returns:
        ``ok`` when the node says that it is installing, ``unknown`` for any other text, or
        ``None`` without an answer.
    """
    if not parts:
        return None
    return "ok" if says_installing(parts) else "unknown"


class InstallLog:
    """The note of one run."""

    def __init__(self, cache_dir: Path, inputs: DmInputs) -> None:
        """Start without a note.

        Args:
            cache_dir: The cache directory, once it passed the trust check.
            inputs: What the command was planned from, and confirmed.
        """
        self._cache_dir = cache_dir
        self._node = inputs.destination.label
        self._note: InstallNote | None = None
        self._replaced: tuple[InstallNote, ...] = ()
        self._settled = False
        self.what = f"the note of the install ({cache_dir / INSTALLS_FILENAME})"

    def refreshed(self, inputs: DmInputs) -> DmInputs:
        """Return the inputs with the replies and installs stored by now.

        The caller holds the lock. The reply shown to the person who confirmed is kept by its
        id: another one that came since refuses the command.
        """
        shown = inputs.install.reply if inputs.install is not None else None
        facts = install_facts(self._cache_dir, NodeId.from_hex(self._node.removeprefix("!")))
        facts = dataclasses.replace(facts, confirmed_id="" if shown is None else shown.id)
        return dataclasses.replace(inputs, install=facts)

    def begin(self, now: float) -> bool:
        """Note that the node is about to be asked. The caller holds the journal's lock.

        Args:
            now: The time, in Unix seconds.

        Returns:
            Whether the command may go on: ``False`` when the note cannot be written.
        """
        notes = read_installs(self._cache_dir)
        if notes is None:
            return False
        self._replaced = tuple(note for note in notes if note.node == self._node)
        self._note = InstallNote(self._node, now)
        return write_installs(self._cache_dir, with_install(notes, self._note))

    def settle(
        self, ctx: CliContext, *, handed_over: bool, answer: Answer | None, timeout: float
    ) -> None:
        """Take the note back if the command never left the gateway, once; warn when that fails.

        The one it replaced comes back then: it still says which ``!ota`` answers are too old.

        An interrupt can cut this off, and then it is called again.

        Args:
            ctx: The shared CLI context.
            handed_over: Whether the gateway may have got the command.
            answer: What came, if the command was sent.
            timeout: How long to wait for the lock, in seconds.
        """
        if self._settled:
            return
        out = handed_over and not (answer is not None and answer.never_left)
        if self._note is not None and not out and not self._take_back(timeout=timeout):
            ctx.warn(
                f"The command was not sent, but {self.what} could not be taken back, so mesh "
                "may refuse the next install on this node for ten minutes."
            )
        self._settled = True

    def _take_back(self, *, timeout: float) -> bool:
        try:
            with exclusive_lock(self._cache_dir / JOURNAL_FILENAME, timeout=timeout):
                notes = read_installs(self._cache_dir)
                if notes is None:
                    return False
                if self._note not in notes:
                    return True  # nothing of ours is there
                kept = tuple(note for note in notes if note != self._note)
                return write_installs(self._cache_dir, (*kept, *self._replaced))
        except (OSError, DbError):
            return False


def report_install(ctx: CliContext, plan: DmPlan, answer: Answer, *, hinted: bool) -> None:
    """Say what came of ``!install`` and what to ask next, and claim no success.

    Args:
        ctx: The shared CLI context.
        plan: The plan of the command that was handed to the gateway.
        answer: What came.
        hinted: Whether the ``Next:`` block follows, which names what to ask then.
    """
    if plan.command is not DmCommand.INSTALL:
        return
    node = plan.destination
    if answer.never_left:
        ctx.warn(
            f"The gateway reports that it did not send {plan.text}, so {node} does not know of it."
        )
        return
    ids = node.removeprefix("!"), plan.gateway.removeprefix("!")
    then = (
        ""
        if hinted
        else f" Wait about a minute, then see what it runs: `mesh dm ask {ids[0]} ver --gateway "
        f"{ids[1]} --transmit`, with the options that reach the gateway. With --record too, the "
        "database follows."
    )
    if says_installing(answer.parts):
        ctx.info(
            f"{node} answered that it installs the image and reboots. mesh does not see whether "
            f"that works.{then}"
        )
        return
    said = "The answer does not begin with OK installing" if answer.parts else "Without an answer"
    ctx.warn(f"{said}, so whether {node} installs the image is not known.{then}")

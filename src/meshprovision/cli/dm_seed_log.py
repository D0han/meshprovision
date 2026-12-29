"""Keeps the note of an image transfer in step with what happened to the command.

The note is written before ``!seed`` is sent, as the airtime charge is, so that a run cut off
right after it still leaves one. Afterwards :meth:`SeedLog.settle` takes it back when the
command never left the gateway, marks it when the node answered ``OK``, and leaves it as it
is when nobody can tell. A ``!seed stop`` answered with ``OK``, or with that no transfer runs,
removes it. The other commands of
``mesh dm`` pass through without effect, but whichever stores a reply calls
:func:`note_finish`, so that a finished transfer stays finished when the reply is deleted.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Final

from meshprovision.db.locking import exclusive_lock
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.dm.ask import says_none_running, says_ok
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import (
    SEEDS_FILENAME,
    active_seeds,
    finished_by,
    finishes,
    read_seeds,
    with_finishes,
    write_seeds,
)
from meshprovision.errors import DbError
from meshprovision.remote.plan_types import SeedNote

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.dm.ask import Answer
    from meshprovision.dm.store import StoredReply
    from meshprovision.remote.dm_plan import DmInputs, DmPlan

__all__ = ["SEED_COMMANDS", "SeedLog", "note_finish", "report_seed", "seed_result"]

_LOCK_SECONDS: Final[float] = 5.0
"""How long :func:`note_finish` waits for another run of mesh."""

SEED_COMMANDS: Final[tuple[DmCommand, ...]] = (DmCommand.SEED, DmCommand.SEED_STOP)
"""The commands that change what a node does."""


def seed_result(command: DmCommand, parts: Sequence[str]) -> str | None:
    """Return what the answer to a seed command says, for ``--json``.

    Args:
        command: The command.
        parts: The text of the answer, one item per message.

    Returns:
        ``ok``, ``none_running`` when a node asked to stop sends nothing, ``unknown`` for text
        of any other form, or ``None`` without an answer or for another command.
    """
    if command not in SEED_COMMANDS or not parts:
        return None
    if command is DmCommand.SEED_STOP and says_none_running(parts):
        return "none_running"
    return "ok" if says_ok(parts) else "unknown"


class SeedLog:
    """The note of one run."""

    def __init__(self, cache_dir: Path, inputs: DmInputs) -> None:
        """Start without a note.

        Args:
            cache_dir: The cache directory, once it passed the trust check.
            inputs: What the command was planned from.
        """
        self._cache_dir = cache_dir
        self._command = inputs.command
        self._node = inputs.destination.label
        self._target = inputs.seed_target
        self._version = inputs.destination.firmware.strip()
        self._note: SeedNote | None = None
        self._replaced: tuple[SeedNote, ...] = ()
        self._settled = False
        self.what = f"the note of the transfer ({cache_dir / SEEDS_FILENAME})"

    def refreshed(self, inputs: DmInputs) -> DmInputs:
        """Return the inputs with the transfers noted by now. The caller holds the lock."""
        if inputs.seed is None:
            return inputs
        seed = dataclasses.replace(inputs.seed, notes=active_seeds(self._cache_dir))
        return dataclasses.replace(inputs, seed=seed)

    def begin(self, now: float) -> bool:
        """Note that the node is about to be asked. The caller holds the journal's lock.

        Args:
            now: The time, in Unix seconds.

        Returns:
            Whether the command may go on: ``False`` when the note cannot be written.
        """
        if self._command is not DmCommand.SEED:
            return True
        notes = read_seeds(self._cache_dir)
        if notes is None:
            return False
        notes = with_finishes(self._cache_dir, notes)
        self._replaced = tuple(note for note in notes if note.node == self._node)
        self._note = SeedNote(self._node, self._target, now, self._version)
        others = (note for note in notes if note.node != self._node)
        return write_seeds(self._cache_dir, (*others, self._note))

    def settle(
        self, ctx: CliContext, *, handed_over: bool, answer: Answer | None, timeout: float
    ) -> None:
        """Bring the note in line with how the command ended, once; warn when that fails.

        An interrupt can cut this off, and then it is called again.

        Args:
            ctx: The shared CLI context.
            handed_over: Whether the gateway may have got the command.
            answer: What came, if the command was sent.
            timeout: How long to wait for the lock, in seconds.
        """
        if self._settled:
            return
        result = None if answer is None else seed_result(self._command, answer.parts)
        confirmed = handed_over and result in ("ok", "none_running")
        out = handed_over and not (answer is not None and answer.never_left)
        if self._command is DmCommand.SEED:
            wanted = self._note is not None and (confirmed or not out)
        else:
            wanted = confirmed and self._command is DmCommand.SEED_STOP
        if wanted and not self._update(confirmed=confirmed, timeout=timeout):
            ctx.warn(
                f"The note of the transfer ({self._cache_dir / SEEDS_FILENAME}) could not be "
                "updated, so `mesh dm seed-status` and the next seed may go by an old one."
            )
        self._settled = True

    def _update(self, *, confirmed: bool, timeout: float) -> bool:
        try:
            with exclusive_lock(self._cache_dir / JOURNAL_FILENAME, timeout=timeout):
                notes = read_seeds(self._cache_dir)
                if notes is None:
                    return False
                mine = tuple(note for note in notes if note.node == self._node)
                others = tuple(note for note in notes if note.node != self._node)
                if self._command is DmCommand.SEED_STOP:
                    after: tuple[SeedNote, ...] = ()
                elif self._note is None or mine != (self._note,):
                    return True  # nothing of ours is there
                elif confirmed:
                    after = (dataclasses.replace(self._note, confirmed=True),)
                else:
                    after = self._replaced
                return mine == after or write_seeds(self._cache_dir, (*others, *after))
        except (OSError, DbError):
            return False


def note_finish(ctx: CliContext, cache_dir: Path, reply: StoredReply) -> None:
    """Write to a transfer's note that it is over, if a reply just stored says so.

    The store deletes old replies, and the note must not count as running again then. A
    failure is a warning: while the reply is there, it is read instead.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        reply: The reply.
    """

    def is_over(note: SeedNote) -> bool:
        return note.finished_at is None and finishes(note, reply)

    if not any(map(is_over, read_seeds(cache_dir) or ())):
        return
    written = False
    try:
        with exclusive_lock(cache_dir / JOURNAL_FILENAME, timeout=_LOCK_SECONDS):
            notes = read_seeds(cache_dir)
            if notes is not None:
                after = [finished_by(note, reply) if is_over(note) else note for note in notes]
                written = write_seeds(cache_dir, after)
    except (OSError, DbError):
        pass  # told below
    if not written:
        ctx.warn(
            f"That the transfer of {reply.node.display} is over could not be written to "
            f"{cache_dir / SEEDS_FILENAME}, so mesh knows it only while it keeps this reply."
        )


def report_seed(ctx: CliContext, plan: DmPlan, answer: Answer, *, hinted: bool) -> None:
    """Say what a seed command came to, and claim no more than the answer does.

    Args:
        ctx: The shared CLI context.
        plan: The plan of the command that was handed to the gateway.
        answer: What came.
        hinted: Whether the ``Next:`` block follows, which names what to ask then.
    """
    if plan.command not in SEED_COMMANDS:
        return
    node = plan.destination
    ids = node.removeprefix("!"), plan.gateway.removeprefix("!")
    ask = f"`mesh dm ask {ids[0]} ota --gateway {ids[1]} --transmit`"
    starting = plan.command is DmCommand.SEED
    parts = answer.parts
    if answer.never_left:
        left = "does not know of it" if starting else "goes on if it was sending"
        ctx.warn(f"The gateway reports that it did not send {plan.text}, so {node} {left}.")
        return
    result = seed_result(plan.command, parts)
    if result == "none_running":
        ctx.info(
            f"{node} answered that it sends no image. mesh counts no transfer of it as running."
        )
        return
    if result == "ok":
        if starting:
            then = (
                f": {ask} shows how far it is, and `mesh dm seed-stop {ids[0]} --gateway "
                f"{ids[1]} --transmit` ends it."
            )
            ctx.info(
                f"{node} answered OK. What it does from here on mesh does not see"
                f"{'.' if hinted else then}"
            )
        else:
            ctx.info(f"{node} answered OK. mesh counts no transfer of it as running any more.")
        return
    said = "The answer does not begin with OK" if parts else "Without an answer"
    doubt = "sends the image it holds" if starting else "has stopped"
    then = "" if hinted else f" Ask it in a minute: {ask}."
    ctx.warn(f"{said}, so whether {node} {doubt} is not known.{then}")

"""Keeps the note of an image transfer in step with what happened to the command.

The note is written before ``!seed`` is sent, as the airtime charge is, so that a run cut off
right after it still leaves one. Afterwards :meth:`SeedLog.settle` takes it back when the
command never left the gateway or the node declined it, marks it when the node answered that it
sends the image or that it is busy with another one, and leaves it as it is when nobody can
tell. A ``!seed stop`` answered with ``OK seed stopped``, or with that no transfer runs or can
run, removes it. The other commands of
``mesh dm`` pass through without effect, but whichever stores a reply calls
:func:`note_finish`, so that a finished transfer stays finished when the reply is deleted.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Final

from meshprovision.db.locking import exclusive_lock
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.dm.answers import DECLINED, STARTED, act_answer
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seed_lines import ActAnswer, SeedState
from meshprovision.dm.seeds import (
    SEEDS_FILENAME,
    active_seeds,
    end_state,
    finished_by,
    read_seeds,
    with_finishes,
    write_seeds,
)
from meshprovision.errors import DbError
from meshprovision.remote.plan_types import SeedNote

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.dm.ask import Answer
    from meshprovision.dm.store import StoredReply
    from meshprovision.remote.dm_plan import DmInputs, DmPlan

__all__ = ["SEED_COMMANDS", "STOPPED", "SeedLog", "note_finish", "report_seed"]

_LOCK_SECONDS: Final[float] = 5.0
"""How long :func:`note_finish` waits for another run of mesh."""

SEED_COMMANDS: Final[tuple[DmCommand, ...]] = (DmCommand.SEED, DmCommand.SEED_STOP)
"""The commands that change what a node does."""

STOPPED: Final[frozenset[ActAnswer]] = frozenset(
    {ActAnswer.OK, ActAnswer.NONE_RUNNING, ActAnswer.NOT_SUPPORTED}
)
"""The answers to ``!seed stop`` after which the node sends no image."""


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
        parts = [] if answer is None or not handed_over else answer.parts
        result = act_answer(self._command, parts, target=self._target)
        out = handed_over and not (answer is not None and answer.never_left)
        if self._command is DmCommand.SEED:
            is_settled = not out or result in STARTED or result in DECLINED
            wanted = self._note is not None and is_settled
        else:
            wanted = result in STOPPED and self._command is DmCommand.SEED_STOP
        if wanted and not self._update(result, timeout=timeout):
            ctx.warn(
                f"The note of the transfer ({self._cache_dir / SEEDS_FILENAME}) could not be "
                "updated, so `mesh dm seed-status` and the next seed may go by an old one."
            )
        self._settled = True

    def _update(self, result: ActAnswer | None, *, timeout: float) -> bool:
        """Write what the answer makes of the note; without one the command did not go out."""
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
                elif result in STARTED:
                    after = (dataclasses.replace(self._note, confirmed=True),)
                elif result is ActAnswer.BUSY:
                    after = (dataclasses.replace(self._note, state=SeedState.BUSY.value),)
                else:
                    after = self._replaced
                return mine == after or write_seeds(self._cache_dir, (*others, *after))
        except (OSError, DbError):
            return False


def _finished(note: SeedNote, reply: StoredReply) -> SeedNote:
    """Return the note, ended by the reply if that says so and the note does not yet."""
    state = None if note.finished_at is not None else end_state(note, reply)
    return note if state is None else finished_by(note, reply, state)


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
        return note.finished_at is None and end_state(note, reply) is not None

    if not any(map(is_over, read_seeds(cache_dir) or ())):
        return
    written = False
    try:
        with exclusive_lock(cache_dir / JOURNAL_FILENAME, timeout=_LOCK_SECONDS):
            notes = read_seeds(cache_dir)
            if notes is not None:
                after = [_finished(note, reply) for note in notes]
                written = write_seeds(cache_dir, after)
    except (OSError, DbError):
        pass  # told below
    if not written:
        ctx.warn(
            f"That the transfer of {reply.node.display} is over could not be written to "
            f"{cache_dir / SEEDS_FILENAME}, so mesh knows it only while it keeps this reply."
        )


_NOT_STARTED: Final[Mapping[ActAnswer, str]] = {
    ActAnswer.NO_IMAGE: "it holds no image that it can send on",
    ActAnswer.BUSY: "it is busy with another transfer, in either direction, or with an install",
    ActAnswer.NOT_DIRECT: "{target} is no direct neighbour of it",
    ActAnswer.BAD_ID: "it does not take the id {target}",
    ActAnswer.NOT_SUPPORTED: "its firmware has no LoRa updates, or they are not running",
}
"""Why a node that declined ``!seed`` sends nothing, by its answer."""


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
    node, starting = plan.destination, plan.command is DmCommand.SEED
    if answer.never_left:
        left = "does not know of it" if starting else "goes on if it was sending"
        ctx.warn(f"The gateway reports that it did not send {plan.text}, so {node} {left}.")
        return
    result = act_answer(plan.command, answer.parts, target=plan.seed_target)
    if starting:
        _report_start(ctx, plan, result, hinted=hinted)
    elif result is ActAnswer.NONE_RUNNING:
        ctx.info(
            f"{node} answered that it sends no image. mesh counts no transfer of it as running."
        )
    elif result is ActAnswer.NOT_SUPPORTED:
        ctx.info(
            f"{node} answered that {_NOT_STARTED[result]}, so it sends no image. mesh counts no "
            "transfer of it as running."
        )
    elif result is ActAnswer.OK:
        ctx.info(f"{node} answered OK. mesh counts no transfer of it as running any more.")
    else:
        _report_doubt(ctx, plan, result, "has stopped", hinted=hinted)


def _report_start(ctx: CliContext, plan: DmPlan, result: ActAnswer | None, *, hinted: bool) -> None:
    """Say what the answer to ``!seed`` means."""
    node, target = plan.destination, plan.seed_target
    gateway, id_ = plan.gateway.removeprefix("!"), node.removeprefix("!")
    ask = _ask(plan)
    if result in STARTED:
        then = (
            f" {ask} shows how far it is, and `mesh dm seed-stop {id_} --gateway "
            f"{gateway} --transmit` ends it."
        )
        said = (
            f"{node} answered OK: it starts to send the image to {target}. It writes to the "
            "gateway when that ends; mesh sees that only while it listens."
            if result is ActAnswer.OK
            else f"{node} is already sending the image to {target}: it is the same transfer, and "
            "this command changed nothing. Its result goes to the node that started it, if that "
            "was done with !seed, so ask for `ota` to see how it ends."
        )
        ctx.info(f"{said}{'' if hinted else then}")
    elif result is not None and (reason := _NOT_STARTED.get(result)):
        look = _ask(plan, _LOOK_AT.get(result, "ota"))
        then = "" if hinted else f" To see more: {look}."
        noted = (
            "mesh starts no other transfer until its answer to `ota` shows that none runs."
            if result is ActAnswer.BUSY
            else "mesh notes no transfer."
        )
        ctx.warn(f"{node} did not start it: {reason.format(target=target)}. {noted}{then}")
    else:
        _report_doubt(ctx, plan, result, "sends the image it holds", hinted=hinted)


_LOOK_AT: Final[Mapping[ActAnswer, str]] = {
    ActAnswer.NOT_DIRECT: "directs",
    ActAnswer.BAD_ID: "directs",
    ActAnswer.NOT_SUPPORTED: "ver",
}
"""What to ask a node that declined, where that is not ``ota``."""


def _ask(plan: DmPlan, command: str = "ota") -> str:
    ids = plan.destination.removeprefix("!"), plan.gateway.removeprefix("!")
    return f"`mesh dm ask {ids[0]} {command} --gateway {ids[1]} --transmit`"


def _report_doubt(
    ctx: CliContext, plan: DmPlan, result: ActAnswer | None, doubt: str, *, hinted: bool
) -> None:
    said = "Without an answer" if result is None else "mesh does not know this answer"
    then = "" if hinted else f" Ask it in a minute: {_ask(plan)}."
    ctx.warn(f"{said}, so whether {plan.destination} {doubt} is not known.{then}")

"""What the answer to ``!seed``, ``!seed stop`` or ``!install`` means for mesh.

Pure: no I/O and no clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.seed_lines import ActAnswer, seed_results

__all__ = ["ACT_COMMANDS", "DECLINED", "STARTED", "act_answer"]

ACT_COMMANDS: Final[tuple[DmCommand, ...]] = (
    DmCommand.SEED,
    DmCommand.SEED_STOP,
    DmCommand.INSTALL,
)
"""The commands that change what a node does."""

STARTED: Final[frozenset[ActAnswer]] = frozenset({ActAnswer.OK, ActAnswer.ALREADY})
"""The answers to ``!seed`` after which the transfer asked for runs."""

DECLINED: Final[frozenset[ActAnswer]] = frozenset(
    {
        ActAnswer.NO_IMAGE,
        ActAnswer.BUSY,
        ActAnswer.NOT_DIRECT,
        ActAnswer.BAD_ID,
        ActAnswer.ALREADY_INSTALLED,
        ActAnswer.NOT_READY,
        ActAnswer.NOT_SUPPORTED,
    }
)
"""The answers of a node that did not do what was asked.

Nothing of it is noted then, but for a node too busy to send: another transfer may be running."""


def act_answer(command: DmCommand, parts: Sequence[str], *, target: str = "") -> ActAnswer | None:
    """Tell what a node answered to a command that changes something.

    Args:
        command: The command.
        parts: The text of the answer, one item per message.
        target: For ``!seed``, the ``!hex`` label of the node that is to receive the image.

    Returns:
        ``None`` without an answer or for another command, and :attr:`ActAnswer.UNKNOWN` unless
        the whole text is one answer mesh knows, about ``target``. The result of a transfer
        that came with it is left aside.
    """
    if command not in ACT_COMMANDS or not parts:
        return None
    rest = [part for part in parts if part.strip() and not _is_result(part)]
    parsed = parse_reply(command, rest)
    named = parsed.fields.get("seed_target")
    if "answer" not in parsed.fields or parsed.unparsed:
        return ActAnswer.UNKNOWN
    if named is not None and target and named != target.removeprefix("!"):
        return ActAnswer.UNKNOWN
    return ActAnswer(str(parsed.fields["answer"]))


def _is_result(part: str) -> bool:
    """Whether a message is nothing but the result of a transfer."""
    return len(part.strip().splitlines()) == 1 and bool(seed_results([part]))

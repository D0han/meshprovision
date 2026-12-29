"""How far the firmware transfers of a node are, by its stored answers and mesh's notes.

Reads the reply store and ``dm/seeds.json`` and writes nothing. A sending node counts the
parts its receiver confirmed, a receiving one those it stored, so the two can differ. The
rates are worked out in :mod:`meshprovision.dm.estimate`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from meshprovision.dm.answers import act_answer
from meshprovision.dm.estimate import Estimate, Sample, estimate
from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.seed_lines import ENDED_STATES, ActAnswer, SeedState, seed_results
from meshprovision.dm.seeds import read_seeds, with_finishes
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore, StoredReply
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import SeedNote

__all__ = ["Holding", "Progress", "Sending", "Transfer", "node_progress", "transfer_of"]

_OTA_PARSER_PREFIX: Final[str] = f"{DmCommand.OTA}/"
_STOPPED: Final[frozenset[ActAnswer]] = frozenset({ActAnswer.OK, ActAnswer.NONE_RUNNING})


@dataclass(frozen=True, slots=True)
class Sending:
    """What a node last said of the image it sends.

    Attributes:
        at: When that was stored, in Unix seconds.
        target: The ``!hex`` label of the receiving node.
        state: The state of the transfer.
        done: The parts the receiver confirmed.
        total: The parts there are.
        version: The version of the image the node held then, or ``""``.
        fields: The parsed fields that say so.
        is_result: Whether the node wrote it by itself, when the transfer had ended.
        estimate: The rate and the time left.
    """

    at: float
    target: str
    state: str
    done: int
    total: int
    version: str
    fields: Mapping[str, object]
    is_result: bool = False
    estimate: Estimate | None = None


@dataclass(frozen=True, slots=True)
class Holding:
    """What a node last said of the image it holds or receives.

    Attributes:
        at: When that was stored, in Unix seconds.
        state: ``rx`` while it receives, and the other states of an image.
        version: The version of the image, or ``""``.
        done: The parts it stored.
        total: The parts there are, 0 without an image.
        fields: The parsed fields of the answer.
        estimate: The rate and the time left.
    """

    at: float
    state: str
    version: str
    done: int
    total: int
    fields: Mapping[str, object]
    estimate: Estimate | None = None


@dataclass(frozen=True, slots=True)
class Transfer:
    """A transfer mesh noted, from both ends.

    Attributes:
        note: The note.
        sender: What its sender said of it since it was asked, or ``None``.
        receiver: What its receiver said since then of the image it holds, or ``None``.
        is_other_image: Whether that is another image than the one sent.
    """

    note: SeedNote
    sender: Sending | None
    receiver: Holding | None
    is_other_image: bool = False


@dataclass(frozen=True, slots=True)
class Progress:
    """What is known of the transfers of one node.

    Attributes:
        node: The node.
        holds: The image it holds, by its newest answer to ``!ota``; ``None`` without one.
        sends: The image it sends or sent, ``None`` when it last named none.
        transfer: The transfer noted for it, from both ends, if there is one.
        has_unread: Whether its newest answer to ``!ota`` is of a form mesh cannot read.
        notes_readable: Whether the notes could be read.
        unusable: How many stored files of the node could not be read.
    """

    node: NodeId
    holds: Holding | None
    sends: Sending | None
    transfer: Transfer | None
    has_unread: bool = False
    notes_readable: bool = True
    unusable: int = 0


def _number(fields: Mapping[str, object], name: str) -> int:
    return int(str(fields.get(name, 0)))


def _ota_fields(reply: StoredReply) -> Mapping[str, object] | None:
    """Return what an answer to ``!ota`` says, ``None`` for any other reply."""
    parsed = parse_reply(reply.command, reply.parts)
    return parsed.fields if (parsed.parser or "").startswith(_OTA_PARSER_PREFIX) else None


def _holdings(replies: Sequence[StoredReply]) -> list[Holding]:
    return [
        Holding(
            at=reply.stored_at.timestamp(),
            state=str(fields.get("ota_state", "")),
            version=str(fields.get("ota_version", "")),
            done=_number(fields, "ota_done"),
            total=_number(fields, "ota_total"),
            fields=fields,
        )
        for reply in replies
        if (fields := _ota_fields(reply)) is not None
    ]


def _sendings(replies: Sequence[StoredReply]) -> list[tuple[float, Sending | None]]:
    """Return what each reply says of a transfer, with ``None`` where it says that none runs."""
    found: list[tuple[float, Sending | None]] = []
    for reply in replies:
        at = reply.stored_at.timestamp()
        fields = _ota_fields(reply)
        if fields is not None:
            found.append((at, _sending(at, fields)))
        elif results := seed_results(reply.parts):
            last = results[-1]
            said = {
                "seed_target": last.target.removeprefix("!"),
                "seed_state": last.state.value,
                "seed_done": last.done,
                "seed_total": last.total,
            }
            found.append((at, _sending(at, said, is_result=True)))
        elif reply.command is DmCommand.SEED_STOP and (
            act_answer(reply.command, reply.parts) in _STOPPED
        ):
            found.append((at, None))
    return found


def _sending(at: float, fields: Mapping[str, object], *, is_result: bool = False) -> Sending | None:
    if fields.get("seed_state", SeedState.IDLE) == SeedState.IDLE:
        return None
    return Sending(
        at=at,
        target=f"!{fields['seed_target']}",
        state=str(fields["seed_state"]),
        done=_number(fields, "seed_done"),
        total=_number(fields, "seed_total"),
        version=str(fields.get("ota_version", "")),
        fields=fields,
        is_result=is_result,
    )


def _send_sample(at: float, sending: Sending | None) -> Sample:
    if sending is None:
        return Sample(at)
    is_running = not sending.is_result and sending.state not in ENDED_STATES
    key = f"{sending.target} {sending.version}"
    return Sample(at, sending.done, sending.total, key, is_running)


def _hold_sample(holding: Holding) -> Sample:
    is_partial = holding.state == "ready" and holding.done < holding.total
    is_running = holding.state == "rx" or is_partial
    return Sample(holding.at, holding.done, holding.total, holding.version, is_running)


def _counted(samples: Sequence[Sample], start: float) -> Estimate | None:
    """Estimate from the answers after ``start``, unless the newest is from before it."""
    is_later = bool(samples) and samples[-1].at > start
    return estimate([sample for sample in samples if sample.at > start or not is_later])


def _last_sending(replies: Sequence[StoredReply], note: SeedNote | None) -> Sending | None:
    """Return what a node last said of the image it sends; ``note`` is of the transfer shown."""
    found = _sendings(replies)
    if not found or (last := found[-1][1]) is None:
        return None
    is_noted = note is not None and note.target == last.target
    start = note.asked_at if note is not None and is_noted else 0.0
    samples = [_send_sample(at, sending) for at, sending in found]
    return dataclasses.replace(last, estimate=_counted(samples, start))


def _last_holding(replies: Sequence[StoredReply], start: float) -> Holding | None:
    found = _holdings(replies)
    if not found:
        return None
    counted = _counted([_hold_sample(holding) for holding in found], start)
    return dataclasses.replace(found[-1], estimate=counted)


def _note_of(label: str, notes: Sequence[SeedNote]) -> SeedNote | None:
    """Return the note to show for a node: one not over before the newest that is."""
    # A node that was too busy sends another image than the one it was asked for.
    mine = [n for n in notes if label in (n.node, n.target) and n.state != SeedState.BUSY]
    return max(mine, key=lambda n: (n.finished_at is None, n.asked_at), default=None)


def _is_past(note: SeedNote, sends: Sending | None) -> bool:
    """Whether the node named another transfer after the one noted was over."""
    if note.finished_at is None or sends is None or sends.target == note.target:
        return False
    return sends.at > note.finished_at


def _transfer(note: SeedNote, sending: Sending | None, holding: Holding | None) -> Transfer:
    """Put both ends together, each only if it said something since the transfer was asked for."""
    is_sender = sending is not None and sending.target == note.target
    sender = sending if is_sender and sending and sending.at > note.asked_at else None
    receiver = holding if holding is not None and holding.at > note.asked_at else None
    sent = (sender.version if sender else "") or note.version
    is_other = receiver is not None and bool(sent) and receiver.version != sent
    return Transfer(note, sender, receiver, is_other)


def transfer_of(cache_dir: Path, note: SeedNote) -> Transfer:
    """Read both ends of a transfer mesh noted. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        note: The note, with its end filled in if one is known.

    Returns:
        What each end said since the transfer was asked for.
    """
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    sender = store.of_node(NodeId.parse(note.node)).replies
    target = store.of_node(NodeId.parse(note.target)).replies
    return _transfer(note, _last_sending(sender, note), _last_holding(target, note.asked_at))


def node_progress(cache_dir: Path, node: NodeId) -> Progress:
    """Read how far the transfers of a node are. Nothing is created or changed.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        node: The node, whether it sends or receives.

    Returns:
        What its stored answers and the notes say.
    """
    store = ReplyStore(cache_dir / REPLIES_DIRNAME)
    stored = store.of_node(node)
    notes = read_seeds(cache_dir)
    note = _note_of(node.display, with_finishes(cache_dir, notes or ()))
    is_sender = note is not None and note.node == node.display
    start = note.asked_at if note is not None and not is_sender else 0.0
    sends = _last_sending(stored.replies, note if is_sender else None)
    holds = _last_holding(stored.replies, start)
    transfer = None
    if note is not None and not (is_sender and _is_past(note, sends)):
        transfer = transfer_of(cache_dir, note)
    asked = [reply for reply in stored.replies if reply.command is DmCommand.OTA]
    return Progress(
        node=node,
        holds=holds,
        sends=sends,
        transfer=transfer,
        has_unread=bool(asked) and _ota_fields(asked[-1]) is None,
        notes_readable=notes is not None,
        unusable=stored.unusable,
    )

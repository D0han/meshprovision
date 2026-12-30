"""Works out what to do next after a ``mesh dm`` command, for :mod:`meshprovision.hints_dm`.

It reads the stored replies and notes in the cache directory and changes nothing. A hint must
never stand in the way of the command it follows: what cannot be read only leaves it out.
Names no transport and no send API (``tests/unit/test_readonly_dm_boundary.py``).
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from meshprovision.cli.dm_seed_log import STOPPED
from meshprovision.cli.next_steps import (
    command_again,
    is_verbose,
    print_next,
    reach_options,
    typed_node,
)
from meshprovision.dm.answers import ACT_COMMANDS, act_answer
from meshprovision.dm.ask import MAX_RETRANSMIT
from meshprovision.dm.installs import install_facts, is_installed
from meshprovision.dm.parse import SEED_RESULT_PARSER, DmCommand, device_facts, parse_reply
from meshprovision.dm.progress import node_progress
from meshprovision.dm.seed_lines import SeedState, seed_results
from meshprovision.dm.seeds import read_seeds
from meshprovision.dm.store import until
from meshprovision.hints_dm import (
    LATER,
    SOON,
    OtaState,
    Route,
    after_directs,
    after_dm_dry_run,
    after_import,
    after_install,
    after_listen,
    after_ota,
    after_progress,
    after_seed,
    after_seed_result,
    after_seed_stop,
    after_show,
    after_silence,
    after_ver,
)
from meshprovision.learn.decide import Skip
from meshprovision.lora_ota import LoraOta, lora_ota_support
from meshprovision.nodeid import NodeId
from meshprovision.remote.dm_install import install_findings
from meshprovision.remote.plan_types import DmNoteCode, DmRefusalCode

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.cli.recording import Recorded
    from meshprovision.dm.ask import Answer
    from meshprovision.dm.parse import ParsedReply
    from meshprovision.dm.progress import Progress
    from meshprovision.dm.store import StoredReply
    from meshprovision.hints import Hint
    from meshprovision.remote.dm_plan import DmPlan

__all__ = [
    "Asked",
    "next_after_answer",
    "next_after_dry_run",
    "next_after_import",
    "next_after_listen",
    "next_after_progress",
    "next_after_show",
    "ota_state",
]


@dataclass(frozen=True, slots=True)
class Asked:
    """The nodes of a command, and what the database has for the one asked.

    Attributes:
        node: The node asked.
        gateway: The gateway.
        recorded: The node's firmware facts in the database, by column.
    """

    node: NodeId
    gateway: NodeId
    recorded: Mapping[str, str] = field(default_factory=dict)


def ota_state(
    cache_dir: Path,
    node: NodeId,
    fields: Mapping[str, object],
    *,
    gateway: NodeId | None = None,
    told_at: float | None = None,
) -> OtaState:
    """Put together what an answer to ``!ota`` says and what mesh noted besides.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        node: The node that answered.
        fields: The parsed fields of its answer, which is stored already.
        gateway: The gateway, if one was named.
        told_at: When it answered, in Unix seconds; ``None`` for now.
    """
    now = time.time()
    told = now if told_at is None else told_at
    label, target = node.display, str(fields.get("seed_target", ""))
    findings = install_findings(label, label, install_facts(cache_dir, node), now)
    known = node_progress(cache_dir, node, now=now)
    return OtaState(
        fields=fields,
        can_install=not any(isinstance(finding.code, DmRefusalCode) for finding in findings),
        sending=None if known.sends is None else known.sends.estimate,
        receiving=None if known.holds is None else known.holds.estimate,
        age=max(0.0, now - told),
        target_is_gateway=gateway is not None and target == gateway.hex,
        receiver_installed=bool(target)
        and is_installed(
            cache_dir, NodeId.from_hex(target), str(fields.get("ota_version", "")), since=told
        ),
    )


def next_after_dry_run(ctx: CliContext, plan: DmPlan, *, json_output: bool) -> None:
    """Say how to send the command whose dry run nothing refused.

    Args:
        ctx: The shared CLI context.
        plan: The plan.
        json_output: Whether a JSON document was printed.
    """
    typed = {DmCommand.SEED: plan.seed_target, DmCommand.INSTALL: plan.destination}
    older = next((n.message for n in plan.notes if n.code is DmNoteCode.IMAGE_OLDER), "")
    hints = after_dm_dry_run(
        command_again("--transmit"),
        types_name_of=typed.get(plan.command, ""),
        has_reach=bool(reach_options()),
        warning=older,
    )
    print_next(ctx, hints, json_output=json_output)


def _next_command_when(plan: DmPlan) -> str:
    """Say when the next command may go out, one as large as the last."""
    estimate = plan.estimate
    if estimate is None or estimate.ledger.budget_seconds is None:
        return SOON
    spent = (estimate.spent_seconds or 0.0) + estimate.ledger.relay_seconds
    fits = spent + estimate.ledger.relay_seconds <= estimate.ledger.budget_seconds
    return SOON if fits else LATER


def next_after_answer(
    ctx: CliContext,
    cache_dir: Path,
    asked: Asked,
    plan: DmPlan,
    answer: Answer,
    *,
    written: Mapping[str, str],
    recording: Recorded,
) -> None:
    """Say what to do after a command that was handed to the gateway.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        asked: The nodes, and what the database had before.
        plan: The plan of the command.
        answer: What came; it is stored already.
        written: The facts of the answer that the database has now, if any.
        recording: What came of recording the answer.
    """
    route = Route(typed_node(asked.gateway), reach_options())
    node, when = typed_node(asked.node), _next_command_when(plan)
    command = plan.command
    known = {**asked.recorded, **written}
    hints: tuple[Hint, ...] = ()
    silent = not answer.parts and command not in ACT_COMMANDS
    said = act_answer(command, answer.parts, target=plan.seed_target)
    if silent and not answer.never_left and answer.nak not in (None, MAX_RETRANSMIT):
        return  # the mesh named another reason, which is printed
    if silent or answer.never_left:
        hints = after_silence(
            route,
            command_again(),
            never_left=answer.never_left,
            acknowledged=answer.acknowledged,
            when=when,
        )
    elif command is DmCommand.SEED:
        target = NodeId.parse(plan.seed_target)
        hints = after_seed(
            node,
            typed_node(target),
            route,
            answer=said,
            target_is_gateway=target == asked.gateway,
            when=when,
        )
    elif command is DmCommand.SEED_STOP:
        hints = after_seed_stop(node, route, confirmed=said in STOPPED, when=when)
    elif command is DmCommand.INSTALL:
        hints = after_install(node, route, answer=said, when=when)
    elif command is DmCommand.DIRECTS:
        hints = after_directs(node)
    else:
        parsed = parse_reply(command, answer.parts)
        hints = _after_facts(
            cache_dir,
            asked,
            parsed,
            known,
            node=node,
            route=route,
            when=when,
            recording=recording,
        )
        if "seed_state" not in parsed.fields or parsed.parser == SEED_RESULT_PARSER:
            result = _after_result(cache_dir, asked.node, answer.parts, node, route, asked.gateway)
            hints = (*result, *hints)[:3]
    print_next(ctx, hints)


def _after_result(
    cache_dir: Path,
    sender: NodeId,
    parts: Sequence[str],
    node: str,
    route: Route,
    gateway: NodeId | None = None,
) -> tuple[Hint, ...]:
    """What follows the last result of a transfer among the messages; none without one.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        sender: The node that wrote them.
        parts: The messages, which are stored already.
        node: The same node, as typed.
        route: How it is reached.
        gateway: The gateway, if one was named.
    """
    results = seed_results(parts)
    if not results:
        return ()
    last = results[-1]
    target = NodeId.parse(last.target)
    note = next(
        (
            note
            for note in read_seeds(cache_dir) or ()
            if (note.node, note.target) == (sender.display, last.target)
        ),
        None,
    )
    return after_seed_result(
        node,
        target.hex,
        route,
        last.state,
        target_is_gateway=target == gateway,
        receiver_installed=note is not None
        and is_installed(cache_dir, target, note.version, since=note.asked_at),
    )


def _after_facts(
    cache_dir: Path,
    asked: Asked,
    parsed: ParsedReply,
    known: Mapping[str, str],
    *,
    node: str,
    route: Route,
    when: str,
    recording: Recorded,
) -> tuple[Hint, ...]:
    """What follows an answer to ``!ver`` or ``!ota``; none for one mesh cannot read."""
    if (parsed.parser or "").startswith(f"{DmCommand.OTA}/"):
        state = ota_state(cache_dir, asked.node, parsed.fields, gateway=asked.gateway)
        recorded = known.get("firmware_version", "")
        if recording.doubt in (Skip.IMAGE_LEFT_OVER, Skip.HUB_IMAGE):  # ver tells nothing new
            recorded = str(parsed.fields.get("ota_version", ""))
        return after_ota(
            node,
            route,
            state,
            recorded,
            when,
            is_left_out=bool(recording.would_change) and recording.doubt is None,
        )
    stated = device_facts(parsed)
    if not stated:
        return ()
    return after_ver(
        node,
        route,
        stated=stated,
        recorded=known if recording.skip is Skip.TURNED_OFF else stated,
        lora_ota=lora_ota_support(known.get("build_env", "")) in (LoraOta.NODE, LoraOta.HUB),
        image_waits=parsed.fields.get("ota_state") == "ready",
        when=when,
    )


def next_after_import(
    ctx: CliContext,
    cache_dir: Path,
    reply: StoredReply,
    *,
    is_left_out: bool,
    json_output: bool,
) -> None:
    """Say what to do with a pasted answer that was stored.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        reply: The answer, as stored.
        is_left_out: Whether it states what the node runs, and the operator turned recording off.
        json_output: Whether a JSON document was printed.
    """
    parsed = parse_reply(reply.command, reply.parts)
    is_ota = (parsed.parser or "").startswith(f"{DmCommand.OTA}/")
    hints = after_import(
        typed_node(reply.node),
        is_left_out=is_left_out,
        state=ota_state(cache_dir, reply.node, parsed.fields) if is_ota else None,
        has_pages=reply.command is DmCommand.DIRECTS and parsed.parser is not None,
        result=_after_result(cache_dir, reply.node, reply.parts, typed_node(reply.node), Route()),
    )
    print_next(ctx, hints, json_output=json_output)


def next_after_show(
    ctx: CliContext, cache_dir: Path, node: NodeId, replies: Sequence[StoredReply]
) -> None:
    """Say what to do after the stored answers of a node were shown.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        node: The node.
        replies: Its answers, the oldest first.
    """
    parsed = [parse_reply(reply.command, reply.parts) for reply in replies]
    dated = until(replies, time.time())
    ota = [
        (reply.stored_at.timestamp(), p.fields)
        for reply, p in zip(replies, parsed, strict=True)
        if reply in dated and (p.parser or "").startswith(f"{DmCommand.OTA}/")
    ]
    unread = replies[-1].id if replies and parsed[-1].parser is None else ""
    state = ota_state(cache_dir, node, ota[-1][1], told_at=ota[-1][0]) if ota else None
    newest = replies[-1].parts if replies else ()
    hints = after_show(
        typed_node(node),
        has_replies=bool(replies),
        state=state,
        unread_id=unread,
        result=_after_result(cache_dir, node, newest, typed_node(node), Route()),
    )
    print_next(ctx, hints)


def next_after_progress(ctx: CliContext, cache_dir: Path, known: Progress) -> None:
    """Say what to do after the progress of a node's transfers was shown.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        known: What was shown.
    """
    node, sends, holds = typed_node(known.node), known.sends, known.holds
    result: tuple[Hint, ...] = ()
    state = None
    if sends is not None and sends.is_result:
        target = NodeId.parse(sends.target)
        version = holds.version if holds else ""
        result = after_seed_result(
            node,
            target.hex,
            Route(),
            SeedState(sends.state),
            receiver_installed=is_installed(cache_dir, target, version, since=sends.at),
        )
    elif holds is not None:
        # The answer may name a transfer that a later one says was stopped.
        fields = {
            name: value
            for name, value in holds.fields.items()
            if sends is not None or not name.startswith("seed_")
        }
        state = ota_state(cache_dir, known.node, fields, told_at=holds.at)
    unheard = ""
    pair = known.transfer
    if pair is not None and pair.note.finished_at is None:
        is_sender = pair.note.node == known.node.display
        other = pair.receiver if is_sender else pair.sender
        label = pair.note.target if is_sender else pair.note.node
        unheard = "" if other is not None else label.removeprefix("!")
    print_next(ctx, after_progress(node, state, unheard=unheard, result=result))


def next_after_listen(
    ctx: CliContext,
    cache_dir: Path,
    replies: Sequence[StoredReply],
    *,
    gateway: NodeId,
    ignored: int,
) -> None:
    """Say what to do after listening.

    Args:
        ctx: The shared CLI context.
        cache_dir: The cache directory, once it passed the trust check.
        replies: The answers stored, in that order.
        gateway: The node connected to.
        ignored: How many packets were left alone.
    """
    route = Route(gateway.hex, reach_options())
    ended = next((reply for reply in reversed(replies) if seed_results(reply.parts)), None)
    result: tuple[Hint, ...] = ()
    if ended is not None:
        sender = ended.node
        result = _after_result(cache_dir, sender, ended.parts, sender.hex, route, gateway)
    hints = after_listen(
        [node.hex for node in dict.fromkeys(reply.node for reply in replies)],
        ignored=0 if is_verbose() else ignored,  # with -v each reason was printed
        retry=command_again(),
        verbose=command_again(before=("-v",)),
        result=result,
    )
    print_next(ctx, hints)

"""Reports what came of ``mesh probe``, has it recorded, and ends with the exit code.

One node has a report and a document of its own; several have the same for each, a summary, and
the highest exit code of them. Names no transport and no send API.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich import box
from rich.table import Table

from meshprovision.cli.common import echo_json
from meshprovision.cli.next_steps import command_again, print_next, typed_node
from meshprovision.cli.probe_asked import note_node_info
from meshprovision.cli.probe_options import MAX_NODES
from meshprovision.cli.probe_output import (
    conflict_json,
    doubt_warning,
    key_warning,
    print_differences,
    print_result,
    result_json,
)
from meshprovision.cli.probe_record import (
    NAMES_ONCE,
    Answered,
    ProbeRecorded,
    owners_by_key,
    record_probes,
    say_recorded,
)
from meshprovision.cli.probe_run import INTERRUPTED
from meshprovision.cli.recording import row_name
from meshprovision.cli.signals import terminate_as_interrupt
from meshprovision.errors import ExitCode
from meshprovision.hints import mesh_line
from meshprovision.hints_probe import after_probe, after_probes
from meshprovision.learn.journal import database_name
from meshprovision.lora_ota import LoraOta
from meshprovision.probe.collect import Outcome
from meshprovision.probe.compare import differences
from meshprovision.probe.record import named_key
from meshprovision.probe.silence import silence_text
from meshprovision.remote.plan_types import ProbeNoteCode, ProbeRefusalCode
from meshprovision.remote.probe_group import GroupPlan, group_to_json, render_group_text
from meshprovision.remote.probe_plan import ProbeKind, ProbePlan
from meshprovision.remote.probe_render import (
    KIND_NAMES,
    probe_plan_to_json,
    render_probe_text,
)
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from meshprovision.cli.common import CliContext
    from meshprovision.cli.probe_options import ProbeOptions, Reach
    from meshprovision.cli.probe_run import ProbeRun, ProbeSession
    from meshprovision.cli.probe_select import Book, Planned
    from meshprovision.hints import Hint
    from meshprovision.nodeid import NodeId

__all__ = ["Report", "report_group_plan", "report_plan"]


def report_plan(ctx: CliContext, plan: ProbePlan, *, transmit: bool, json_output: bool) -> None:
    """Print the plan of one node that was not sent.

    Args:
        ctx: The shared CLI context.
        plan: The plan.
        transmit: Whether it was to be sent.
        json_output: Whether to emit JSON.
    """
    if json_output:
        nothing = ProbeRecorded().to_json_dict()
        echo_json(
            result_json(plan, None, recorded=nothing) if transmit else probe_plan_to_json(plan)
        )
        return
    heading = f"The probe of {plan.destination} was not sent, and nothing was charged."
    ctx.print_out(render_probe_text(plan, heading=heading if transmit else None))


def report_group_plan(
    ctx: CliContext, plan: GroupPlan, *, transmit: bool, json_output: bool
) -> None:
    """Print the plan of several nodes that was not sent.

    Args:
        ctx: The shared CLI context.
        plan: The plan.
        transmit: Whether it was to be sent.
        json_output: Whether to emit JSON.
    """
    if json_output:
        results = [_unasked_json(one, "refused") for one in plan.plans] if transmit else None
        document = group_to_json(plan, results)
        echo_json({**document, "exit_code": int(ExitCode.PROVISIONING)} if transmit else document)
        return
    heading = f"The probe of {len(plan.plans)} node(s) was not sent, and nothing was charged."
    ctx.print_out(render_group_text(plan, heading=heading if transmit else None))


def _unasked_json(plan: ProbePlan, why: str) -> dict[str, object]:
    document = result_json(plan, None, recorded=ProbeRecorded().to_json_dict())
    return {**document, "exit_code": int(ExitCode.PROVISIONING), "not_asked": why}


@dataclass(frozen=True, slots=True)
class _Asked:
    """One node of a run that is over.

    Attributes:
        run: What happened.
        planned: Its row, and its plan before the gateway was connected.
        answered: What came, ``None`` when it was not asked.
        why_not: Why it was not asked, ``""`` when it was.
        is_cut: Whether mesh was interrupted while it was asked: nothing of it is recorded.
    """

    run: ProbeRun
    planned: Planned
    answered: Answered | None
    why_not: str = ""
    is_cut: bool = False

    @property
    def plan(self) -> ProbePlan:
        """The plan it was sent by, or that refused it."""
        return self.run.plan or self.planned.plan

    def exit_code(self, recorded: ProbeRecorded | None) -> int:
        """Return the exit code a probe of this node alone would have."""
        if self.run.failure is not None:
            return int(self.run.failure.exit_code)
        if self.answered is None or not self.answered.result.has_answer:
            return int(ExitCode.PROVISIONING)
        if recorded is not None and recorded.is_conflict:
            return int(ExitCode.PROVISIONING)
        return int(ExitCode.OK)


@dataclass(frozen=True, slots=True)
class Report:
    """Reports a probe that connected.

    Attributes:
        ctx: The shared CLI context.
        book: What the database said.
        planned: The nodes, in the order they were asked.
        group: The plan of all of them.
        options: What was typed.
        reach: How the gateway was reached.
    """

    ctx: CliContext
    book: Book
    planned: tuple[Planned, ...]
    group: GroupPlan
    options: ProbeOptions
    reach: Reach

    def finish(self, session: ProbeSession) -> None:
        """Print and record what came, and end with the exit code.

        Args:
            session: The run, disconnected.

        Raises:
            CacheError: If one node was asked and its answer to ``!ver`` could not be stored,
                once it is printed.
            KeyboardInterrupt: On Ctrl-C while the database is written, once the answers are
                printed.
            SystemExit: With exit code 5 when nothing was answered, a rule refused, or a key
                contradicts; with several nodes, the highest code of them.
        """
        if self.options.is_single:
            self._finish_one(session.runs[0])
        else:
            self._finish_many(session, is_cut=False)

    def interrupted(self, session: ProbeSession) -> None:
        """Print the answers that came before mesh was interrupted.

        Those of a node that was asked in full are recorded, unless it was the only one; those
        of the node that was being asked are not.

        Args:
            session: The run, disconnected.
        """
        for run in session.runs:
            note_node_info(self.ctx.trusted_cache_dir(create=False), run)
        if self.options.is_single:
            self._show_interrupted(session.runs[0])
        elif any(run.result is not None for run in session.runs):
            self._finish_many(session, is_cut=True)

    # --- one node ------------------------------------------------------------------------

    def _finish_one(self, run: ProbeRun) -> None:
        ctx, planned, is_json = self.ctx, self.planned[0], self.options.json_output
        if run.plan is None or run.result is None:
            if run.plan is not None:
                report_plan(ctx, run.plan, transmit=True, json_output=is_json)
            raise SystemExit(int(ExitCode.PROVISIONING))
        asked = self._asked(run, planned)
        answered = asked.answered
        if answered is None:
            raise SystemExit(int(ExitCode.PROVISIONING))
        if not is_json:
            silence = self._silence(asked)
            print_result(ctx, row_name(planned.row), run.plan, run.result, silence=silence)
        [recorded] = self._record([asked], lambda found: _document(asked, found[0]))
        self._say(asked, recorded)
        if not is_json:
            ctx.require_report_written()
        if run.failure is not None:
            raise run.failure
        print_next(ctx, self._hints(run, answered, recorded), json_output=is_json)
        if code := asked.exit_code(recorded):
            raise SystemExit(code)

    def _show_interrupted(self, run: ProbeRun) -> None:
        plan, result = run.plan, run.result
        if plan is None or result is None or not (result.has_answer or result.other_key):
            return
        asked = self._asked(run, self.planned[0], is_cut=True)
        if self.options.json_output:
            echo_json(_document(asked, None))
        else:
            print_result(self.ctx, row_name(asked.planned.row), plan, result)
        self._say_cut(asked)

    def _hints(
        self, run: ProbeRun, answered: Answered, recorded: ProbeRecorded
    ) -> tuple[Hint, ...]:
        """Return what to do next."""
        result, row = answered.result, answered.row
        version_differs = any(d.kind is ProbeKind.VERSION for d in differences(result, row))
        return after_probe(
            typed_node(row.node),
            self.reach.route,
            "" if _is_vain_again(answered) else command_again(),
            has_other_key=bool(result.other_key),
            has_key_doubt=recorded.is_conflict and not result.other_key,
            has_answer=result.has_answer,
            has_recorded=recorded.judged is not None,
            has_version=run.stored is not None and version_differs and not recorded.has_version,
            lora_ota=(recorded.after or row).lora_ota in (LoraOta.NODE, LoraOta.HUB),
        )

    # --- several nodes -------------------------------------------------------------------

    def _finish_many(self, session: ProbeSession, *, is_cut: bool) -> None:
        ctx, is_json = self.ctx, self.options.json_output
        everyone = [
            self._asked(
                run,
                planned,
                is_cut=is_cut and run is session.current,
                why_not=_why_not(session, run, is_cut=is_cut),
            )
            for run, planned in zip(session.runs, self.planned, strict=True)
        ]
        if not is_json:
            for asked in everyone:
                if asked.answered is not None:
                    name = row_name(asked.planned.row)
                    result, silence = asked.answered.result, self._silence(asked)
                    print_result(ctx, name, asked.plan, result, silence=silence)

        def documented(found: Sequence[ProbeRecorded | None]) -> dict[str, object]:
            results = [_in_group(asked, one) for asked, one in zip(everyone, found, strict=True)]
            document = group_to_json(self.group, results, refusals=session.refusals)
            code = max(asked.exit_code(one) for asked, one in zip(everyone, found, strict=True))
            return {**document, "exit_code": int(ExitCode.INTERRUPTED) if is_cut else code}

        recorded = self._record(everyone, documented)
        for asked, one in zip(everyone, recorded, strict=True):
            if asked.is_cut:
                self._say_cut(asked)
            elif asked.answered is not None:
                self._say(asked, one)
        self._summarise(session, everyone, recorded)
        if is_cut:
            return
        print_next(ctx, self._group_hints(everyone, recorded), json_output=is_json)
        if code := max(asked.exit_code(one) for asked, one in zip(everyone, recorded, strict=True)):
            raise SystemExit(code)

    def _summarise(
        self,
        session: ProbeSession,
        everyone: Sequence[_Asked],
        recorded: Sequence[ProbeRecorded],
    ) -> None:
        ctx = self.ctx
        if not self.options.json_output:
            ctx.err.print(_summary(everyone, recorded), markup=False, highlight=False)
        for finding in session.refusals:
            ctx.warn(f"Nothing was sent: {terminal_safe(finding.message)}")
        for asked in everyone:
            if asked.why_not and not session.refusals:
                name = row_name(asked.planned.row)
                ctx.warn(f"not asked: {name}: {terminal_safe(asked.why_not)}")
            if session.stopped and asked.run.is_charged and not asked.run.sent:
                sent = (
                    "it is not known whether its first request"
                    if asked.run.is_sending
                    else "nothing"
                )
                name = row_name(asked.planned.row)
                ctx.warn(f"{name}: {sent} went out, but its airtime stays charged to the journal.")
            if asked.run.failure is not None:
                ctx.warn(terminal_safe(asked.run.failure.message))
        for left in self.group.left_out:
            ctx.info(f"not asked: {left.node}: {terminal_safe(left.reason)}")
        if not self.options.json_output:
            ctx.require_report_written()

    def _group_hints(
        self, everyone: Sequence[_Asked], recorded: Sequence[ProbeRecorded]
    ) -> tuple[Hint, ...]:
        pairs = list(zip(everyone, recorded, strict=True))
        return after_probes(
            self.reach.route,
            silent=[
                typed_node(asked.planned.row.node)
                for asked, one in pairs
                if not (asked.answered and asked.answered.result.has_answer) and not one.is_conflict
            ],
            has_recorded=any(one.judged is not None for one in recorded),
            has_conflict=any(
                asked.answered is not None and bool(asked.answered.result.other_key)
                for asked in everyone
            ),
            limit=MAX_NODES,
        )

    # --- both ----------------------------------------------------------------------------

    def _asked(
        self, run: ProbeRun, planned: Planned, *, is_cut: bool = False, why_not: str = ""
    ) -> _Asked:
        """Put a node together with what its answers are judged by."""
        if run.result is None:
            return _Asked(run, planned, None, why_not=why_not)
        row = planned.row
        answered = Answered(
            result=run.result,
            row=row,
            asked_key=run.request.target.key,
            gateway_key=run.gateway_key,
            version=run.stored,
            admins=self.book.admins,
            owners=owners_by_key(self.book.rows, self.book.keys, row.node),
        )
        return _Asked(run, planned, answered, is_cut=is_cut)

    def _record(
        self,
        everyone: Sequence[_Asked],
        document: Callable[[Sequence[ProbeRecorded | None]], dict[str, object]],
    ) -> tuple[ProbeRecorded, ...]:
        """Write the answers to the database in one save, and print the document.

        The answers cost airtime: whatever ends the writing, the document has them.
        """
        ctx, is_json = self.ctx, self.options.json_output
        cache_dir = ctx.trusted_cache_dir(create=False)
        for asked in everyone:
            note_node_info(cache_dir, asked.run)
        whole = {
            place: asked.answered
            for place, asked in enumerate(everyone)
            if asked.answered is not None and not asked.is_cut
        }
        try:
            with terminate_as_interrupt():
                written = record_probes(ctx, tuple(whole.values()), is_on=self.options.record)
        except BaseException:
            if is_json:
                echo_json(document([None] * len(everyone)))
            ctx.warn("not finished: the answers may not be recorded; see `mesh db learned`")
            raise
        by_place = dict(zip(whole, written, strict=True))
        recorded = tuple(
            by_place.get(place) or _unwritten(asked) for place, asked in enumerate(everyone)
        )
        if is_json:
            echo_json(
                document(
                    [
                        None if asked.is_cut else one
                        for asked, one in zip(everyone, recorded, strict=True)
                    ]
                )
            )
        name = database_name(ctx.settings.db_path)
        for place, one in by_place.items():
            if one.skip is None:
                note_node_info(cache_dir, everyone[place].run, recorded_in=name)
        return recorded

    def _silence(self, asked: _Asked) -> str:
        """Say what it may mean that nothing came back; an interrupt cut the wait short."""
        if asked.answered is None or asked.is_cut:
            return ""
        return silence_text(
            row_name(asked.planned.row),
            asked.answered.result,
            is_link_lost=asked.run.is_link_lost,
            heard_ago=asked.run.heard_ago,
            scan=mesh_line("db", "scan", *self.reach.words),
        )

    def _say(self, asked: _Asked, recorded: ProbeRecorded) -> None:
        """Say what of a node's answers was written, what was not and why, and what is odd."""
        ctx, answered, is_json = self.ctx, asked.answered, self.options.json_output
        if answered is None:
            return
        if not recorded.is_conflict:  # the warning says it
            if recorded.skip is not None and not is_json:
                new_key = b"" if answered.asked_key else named_key(answered.result)
                print_differences(ctx, differences(answered.result, answered.row), new_key)
            say_recorded(ctx, recorded, answered.row, has_names=_has_names(answered))
            is_same = recorded.skip is None and recorded.judged is None and not recorded.left_out
            if answered.result.has_answer and is_same and not is_json:
                who = "it" if self.options.is_single else row_name(answered.row)
                ctx.info(f"Nothing {who} answered differs from the database.")
        self._warn(answered, recorded)

    def _say_cut(self, asked: _Asked) -> None:
        """Say that nothing is recorded of the node that was being asked at an interrupt."""
        ctx, answered = self.ctx, asked.answered
        if answered is None:
            return
        found = _unwritten(asked)
        if not self.options.json_output and not found.is_conflict:
            print_differences(ctx, differences(answered.result, answered.row), b"")
        self._warn(answered, found)
        whose = "" if self.options.is_single else f"{row_name(answered.row)}: "
        ctx.warn(f"{whose}not recorded (interrupted)")
        if _has_names(answered) and not found.is_conflict:
            ctx.info(NAMES_ONCE)

    def _warn(self, answered: Answered, recorded: ProbeRecorded) -> None:
        """Say which packets were ignored, and what a key contradicts."""
        ctx, result = self.ctx, answered.result
        if result.ignored:
            counts = ", ".join(f"{count} {reason}" for reason, count in result.ignored.items())
            ctx.warn(f"Ignored packet(s): {counts}.")
        if result.other_key:
            ctx.warn(key_warning(result.node, answered.asked_key, result.other_key))
        elif recorded.is_conflict:
            named = named_key(result)
            ctx.warn(doubt_warning(result.node, named, answered.gateway_key, recorded.owner))


def _unwritten(asked: _Asked) -> ProbeRecorded:
    """Return what is known of a node whose answers were not judged against the database."""
    answered = asked.answered
    if answered is None:
        return ProbeRecorded()
    return ProbeRecorded(doubt=answered.doubt, owner=_owner(answered))


def _why_not(session: ProbeSession, run: ProbeRun, *, is_cut: bool) -> str:
    """Say why a node was not asked, ``""`` when it was."""
    if run.result is not None:
        return ""
    if session.refusals:
        return session.refusals[0].message
    if run.plan is not None and run.plan.refusals:
        first, why = run.plan.refusals[0], run.plan.why_left_out
        is_empty = first.code is ProbeRefusalCode.NOTHING_TO_ASK and why
        return why if is_empty else first.message
    if is_cut:
        return INTERRUPTED
    return session.stopped


def _is_vain_again(answered: Answered) -> bool:
    """Whether only node info was asked for, and the node got that and stays silent."""
    replies = answered.result.replies
    return bool(replies) and all(
        reply.kind is ProbeKind.NODE_INFO and reply.is_acknowledged for reply in replies
    )


def _in_group(asked: _Asked, recorded: ProbeRecorded | None) -> dict[str, object]:
    if asked.answered is None:
        return _unasked_json(asked.plan, asked.why_not)
    document = _document(asked, recorded)
    return {**document, "exit_code": asked.exit_code(recorded), "not_asked": None}


def _document(asked: _Asked, recorded: ProbeRecorded | None) -> dict[str, object]:
    """Return a node's ``--json`` document; ``recorded`` is ``None`` when mesh was interrupted."""
    answered = asked.answered
    if answered is None:
        return _unasked_json(asked.plan, asked.why_not)
    result, version = answered.result, answered.version
    found = recorded or _unwritten(asked)
    unknown = {"recorded": [], "not_recorded": "interrupted", "left_out": []}
    conflict = None
    if found.doubt is not None and found.is_conflict:
        key = result.other_key or named_key(result)
        conflict = conflict_json(found.doubt.value, key, answered.gateway_key, found.owner)
    return result_json(
        asked.plan,
        result,
        () if conflict else differences(result, answered.row),
        recorded=unknown if recorded is None else recorded.to_json_dict(),
        conflict=conflict,
        reply_id=None if version is None else version.id,
    )


def _owner(answered: Answered) -> NodeId | None:
    return answered.owners.get(named_key(answered.result))


def _has_names(answered: Answered) -> bool:
    """Whether a node info came that says something else than the row."""
    found = differences(answered.result, answered.row)
    return any(difference.kind is ProbeKind.NODE_INFO for difference in found)


def _summary(everyone: Sequence[_Asked], recorded: Sequence[ProbeRecorded]) -> Table:
    """Return a line for each node: what it answered, what was written, and its exit code."""
    table = Table(box=box.SIMPLE_HEAVY, header_style="bold")
    for title in ("Node", "Answered", "Written", "Exit code"):
        table.add_column(title)
    for asked, one in zip(everyone, recorded, strict=True):
        row = asked.planned.row
        table.add_row(
            f"{row_name(row)} ({row.node.hex})",
            _answered_text(asked),
            _written_text(asked, one),
            str(asked.exit_code(one)),
        )
    return table


def _answered_text(asked: _Asked) -> str:
    if asked.answered is None:
        return "not asked"
    replies = asked.answered.result.replies
    if asked.answered.result.other_key:
        return "KEY CONFLICT"
    kinds = [KIND_NAMES[reply.kind] for reply in replies if reply.outcome is Outcome.ANSWERED]
    said = ", ".join(kinds) or "nothing"
    is_dropped = any(note.code is ProbeNoteCode.VERSION_LEFT_OUT for note in asked.plan.notes)
    return f"{said} (!ver left out)" if is_dropped else said


def _written_text(asked: _Asked, recorded: ProbeRecorded) -> str:
    if recorded.is_conflict:
        return "nothing: KEY CONFLICT"
    if asked.is_cut:
        return "nothing: interrupted"
    if recorded.skip is not None:
        return terminal_safe(f"nothing: {recorded.why}")
    if recorded.judged is None:
        return "nothing new" if asked.answered and asked.answered.result.has_answer else "-"
    return f"{len(recorded.judged.noted)} change(s)"

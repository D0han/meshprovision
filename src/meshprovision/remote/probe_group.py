"""The plan of a probe of several nodes: the plan of each, and what they cost together.

The nodes are asked one after the other through one gateway, :data:`PAUSE_SECONDS` apart. What
refuses one of them refuses the whole run before anything is sent, and so does an hour's share of
airtime that is not enough for all of them: half a list is never asked because nobody counted.
What forbids only ``!ver`` to a node leaves that out, and the node is asked for the rest.
Pure, like :mod:`~meshprovision.remote.probe_plan`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from meshprovision.remote.dm_render import ALLOWED_LINE
from meshprovision.remote.plan_types import (
    DmRefusalCode,
    Finding,
    ProbeNoteCode,
    ProbeRefusalCode,
    RefusalCode,
    Verdict,
)
from meshprovision.remote.probe_plan import ProbePlan
from meshprovision.remote.probe_render import KIND_NAMES, probe_plan_to_json
from meshprovision.remote.render import ESTIMATE_LINE, finding_json, finding_lines, rounded
from meshprovision.termsafe import terminal_safe

__all__ = [
    "PAUSE_SECONDS",
    "GroupPlan",
    "LeftOutNode",
    "group_to_json",
    "plan_group",
    "render_group_text",
]

PAUSE_SECONDS: Final[int] = 30
"""How long mesh sends nothing between two nodes. An answer that still comes counts. [policy: the
relays send what they hold; and a gateway passes on one route request in 30 s, ``cooldownMs`` in
``TraceRouteModule.h``]"""


@dataclass(frozen=True, slots=True)
class LeftOutNode:
    """A node of a fleet, or with nothing left to ask, that is not asked. It refuses nothing.

    Attributes:
        node: Its ``!hex`` label.
        code: Why, as ``--json`` names it.
        reason: The same in words.
    """

    node: str
    code: str
    reason: str


@dataclass(frozen=True, slots=True)
class GroupPlan:
    """The plan of a run.

    Attributes:
        gateway: The gateway's label.
        plans: The plan of each node to ask, in the order they are asked.
        left_out: The nodes that are not asked.
        refusals: What speaks against asking all of them together.
        relay_seconds: What one relay is charged for all, ``None`` outside the model.
        spent_seconds: What the last hour's commands cost it, ``None`` when that is not known.
        budget_seconds: An hour's share, ``None`` outside the model.
        longest_seconds: How long the run takes if nobody answers, ``None`` outside the model.
    """

    gateway: str
    plans: tuple[ProbePlan, ...]
    left_out: tuple[LeftOutNode, ...]
    refusals: tuple[Finding, ...]
    relay_seconds: float | None
    spent_seconds: float | None
    budget_seconds: float | None
    longest_seconds: float | None

    @property
    def is_refused(self) -> bool:
        """Whether anything refuses the run: that of one node does."""
        return bool(self.refusals) or any(plan.refusals for plan in self.plans)


def plan_group(
    gateway: str,
    plans: Sequence[ProbePlan],
    left_out: Sequence[LeftOutNode] = (),
    *,
    wait: float | None = None,
) -> GroupPlan:
    """Put the plans of several nodes together.

    Args:
        gateway: The gateway's label.
        plans: The plan of each node, all from one state of the airtime journal.
        left_out: The nodes that were left out before.
        wait: How long to wait for each answer at most, ``None`` for the model's deadline.
    """
    asked = tuple(plan for plan in plans if not _is_empty(plan))
    empty = (
        LeftOutNode(plan.destination, ProbeRefusalCode.NOTHING_TO_ASK.value, plan.why_left_out)
        for plan in plans
        if _is_empty(plan)
    )
    estimates = [plan.estimate for plan in asked if plan.estimate is not None]
    is_modelled = bool(asked) and len(estimates) == len(asked)
    costs = [estimate.ledger.relay_seconds for estimate in estimates]
    spent = estimates[0].spent_seconds if estimates else None
    budget = estimates[0].ledger.budget_seconds if estimates else None
    refusals = [] if asked else [_nobody()]
    if is_modelled and spent is not None and budget is not None and spent + sum(costs) > budget:
        refusals.append(_over_budget(costs, spent, budget))
    waits = [wait or packet.wait_seconds or 0.0 for plan in asked for packet in plan.packets]
    return GroupPlan(
        gateway=gateway,
        plans=asked,
        left_out=(*left_out, *empty),
        refusals=tuple(refusals),
        relay_seconds=sum(costs) if is_modelled else None,
        spent_seconds=spent,
        budget_seconds=budget,
        longest_seconds=sum(waits) + PAUSE_SECONDS * (len(asked) - 1) if is_modelled else None,
    )


def _is_empty(plan: ProbePlan) -> bool:
    """Whether the only thing against a node is that nothing is left to ask it."""
    return [finding.code for finding in plan.refusals] == [ProbeRefusalCode.NOTHING_TO_ASK]


def _nobody() -> Finding:
    return Finding(ProbeRefusalCode.NOTHING_TO_ASK, "no node is left to ask.")


def _over_budget(costs: Sequence[float], spent: float, budget: float) -> Finding:
    fitting, total = 0, spent
    for cost in costs:
        total += cost
        if total > budget:
            break
        fitting += 1
    remedy = (
        f"the first {fitting} of them fit now; name only those, and the others an hour later"
        if fitting
        else "none of them fits now: wait until the older commands are an hour old"
    )
    code = DmRefusalCode.BUDGET_SPENT if fitting or spent else RefusalCode.OVER_POLITE_SHARE
    return Finding(
        code,
        f"asking these {len(costs)} node(s) would cost one relay {sum(costs):.2f} s, and commands "
        f"of the last hour cost it {spent:.2f} s, together over the polite share of {budget:.2f} s "
        f"per rolling hour; {remedy}.",
    )


def render_group_text(plan: GroupPlan, *, heading: str | None = None) -> str:
    """Return the report as text, without a trailing newline.

    Args:
        plan: The plan to report.
        heading: The first line, instead of the one of a dry run.
    """
    verdict = "Verdict: refused, and no node is asked" if plan.is_refused else ALLOWED_LINE
    lines = [
        heading
        or f"Dry run of a probe of {len(plan.plans)} node(s): nothing was sent and no radio was "
        "contacted.",
        ESTIMATE_LINE,
        "",
        verdict,
        *finding_lines("Refused:", plan.refusals),
        f"Nodes, one after the other through {plan.gateway}, {PAUSE_SECONDS} s apart, each request "
        "sent once:",
    ]
    for one in plan.plans:
        lines += _node_lines(one)
    if plan.left_out:
        lines.append("Not asked:")
        lines += [f"  {left.node}: {left.reason}" for left in plan.left_out]
    lines += _total_lines(plan)
    return "\n".join(terminal_safe(line) for line in lines)


def _node_lines(plan: ProbePlan) -> list[str]:
    kinds = ", ".join(KIND_NAMES[packet.kind] for packet in plan.packets)
    cost = "" if plan.estimate is None else f"  {plan.estimate.ledger.relay_seconds:.2f} s"
    notes = (note for note in plan.notes if isinstance(note.code, ProbeNoteCode))
    return [
        f"  {plan.destination}{cost}  {kinds or 'nothing'}",
        *(f"    refused: {finding.code.value}: {finding.message}" for finding in plan.refusals),
        *(f"    note: {note.message}" for note in notes),
    ]


def _total_lines(plan: GroupPlan) -> list[str]:
    if not plan.plans:
        return []
    if plan.relay_seconds is None or plan.longest_seconds is None:
        return ["No airtime estimate: the region or the preset is outside the model."]
    spent = (
        "unknown (the airtime journal cannot be read)"
        if plan.spent_seconds is None
        else f"{plan.spent_seconds:.2f} s"
    )
    share = "" if plan.budget_seconds is None else f" of {plan.budget_seconds:.2f} s an hour"
    return [
        f"All together: {plan.relay_seconds:.2f} s of airtime for each relay{share}; the last "
        f"hour's commands: {spent}",
        f"It takes {max(1, round(plan.longest_seconds / 60))} min at most, if nobody answers.",
    ]


def group_to_json(
    plan: GroupPlan,
    results: Sequence[Mapping[str, object]] | None = None,
    *,
    refusals: Sequence[Finding] = (),
) -> dict[str, object]:
    """Return the ``--json`` document: plain data, no key bytes.

    Args:
        plan: The plan to report.
        results: With ``--transmit``, the document of each node; ``None`` for a dry run, which
            has the plan of each.
        refusals: What the connected gateway added to those of the plan.
    """
    is_refused = plan.is_refused or bool(refusals)

    def number(value: float | None) -> float | None:
        return None if value is None else rounded(value)

    verdict = Verdict.REFUSED if is_refused else Verdict.ALLOWED
    return {
        "dry_run": results is None,
        "sent": any(bool(result["sent"]) for result in results or ()),
        "gateway": plan.gateway,
        "verdict": verdict.value,
        "refusals": [finding_json(finding) for finding in (*plan.refusals, *refusals)],
        "pause_seconds": PAUSE_SECONDS,
        "longest_seconds": number(plan.longest_seconds),
        "airtime": {
            "relay_seconds": number(plan.relay_seconds),
            "spent_seconds": number(plan.spent_seconds),
            "budget_seconds": number(plan.budget_seconds),
        },
        "left_out_nodes": [
            {"node": left.node, "code": left.code, "reason": left.reason} for left in plan.left_out
        ],
        "results": [probe_plan_to_json(one) for one in plan.plans]
        if results is None
        else [*results],
    }

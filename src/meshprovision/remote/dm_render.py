"""The text report and the ``--json`` document of a planned admin command.

Pure, like :mod:`~meshprovision.remote.render`, whose helpers it shares.
"""

from __future__ import annotations

from typing import Final

from meshprovision.remote.budget import REQUEST_BYTES
from meshprovision.remote.dm_plan import DmEstimate, DmPlan
from meshprovision.remote.plan import PATH_CAD_SYMBOLS
from meshprovision.remote.plan_types import Verdict
from meshprovision.remote.render import (
    ESTIMATE_LINE,
    _ledger_json,
    _share,
    finding_json,
    finding_lines,
    rounded,
)
from meshprovision.termsafe import terminal_safe

__all__ = [
    "ALLOWED_LINE",
    "dm_plan_to_json",
    "estimate_json",
    "estimate_lines",
    "render_dm_text",
]

ALLOWED_LINE: Final[str] = (
    "Verdict: allowed offline (every rule that can be checked without the gateway passes)"
)
"""The verdict of a plan that nothing refuses."""


def estimate_lines(estimate: DmEstimate) -> list[str]:
    """Return the deadlines and the airtime of a plan as lines of a report."""
    t, w = estimate.ledger, estimate.ledger_worst_case
    spent = estimate.spent_seconds
    lines = [
        f"Radio: {estimate.region} {estimate.preset}, slot {estimate.slot_ms} ms "
        f"({PATH_CAD_SYMBOLS} CAD symbols assumed)",
        f"Deadline for the first packet of the answer (CW {t.cw} / CW {w.cw}):",
        *(
            f"  {timing.links} link{'' if timing.links == 1 else 's'}: "
            f"{timing.deadline_typical:.1f} s / {timing.deadline_worst_case:.1f} s"
            for timing in estimate.timings
        ),
        f"Airtime, CW {t.cw} / CW {w.cw} (spurious retransmits x{t.spurious_factor:.3f} / "
        f"x{w.spurious_factor:.3f}):",
        f"  gateway      {t.gateway_seconds:.2f} s / {w.gateway_seconds:.2f} s "
        f"({t.gateway_unanswered_seconds:.2f} s if it is not answered)",
        f"  each relay   {t.relay_seconds:.2f} s / {w.relay_seconds:.2f} s "
        f"({t.relay_largest_replies_seconds:.2f} s / {w.relay_largest_replies_seconds:.2f} s "
        "at the largest answer assumed)",
        f"  destination  {t.destination_seconds:.2f} s / {w.destination_seconds:.2f} s",
    ]
    if t.budget_seconds is not None:
        lines.append(
            f"  polite share {t.budget_seconds:.2f} s per relay: {_share(t)} at CW {t.cw}; "
            f"{_share(w)} at CW {w.cw}"
        )
    lines.append(
        "  last hour    unknown (the airtime journal cannot be read)"
        if spent is None
        else f"  last hour    {spent:.2f} s per relay, spent on earlier commands"
    )
    return lines


def render_dm_text(plan: DmPlan, *, heading: str | None = None) -> str:
    """Return the report as text, without a trailing newline.

    Each line is escaped: a line break in a value typed into the database must not add one.

    Args:
        plan: The plan to report.
        heading: The first line, instead of the one of a dry run.

    Returns:
        The lines joined with newlines.
    """
    reply = plan.reply
    packets = len(reply.reply_bytes)
    answer = f"1 packet of {reply.reply_bytes[0]} B expected"
    if packets > 1:
        answer = f"up to {packets} packets of {max(reply.reply_bytes)} B charged"
    lines = [
        heading
        or f"Dry run of {plan.text} to {plan.destination}: nothing was sent and no radio was "
        "contacted.",
        ESTIMATE_LINE,
        "",
        ALLOWED_LINE if plan.verdict is Verdict.ALLOWED else "Verdict: refused",
        *finding_lines("Refused:", plan.refusals),
        *finding_lines("Notes:", plan.notes),
        f"Destination: {plan.destination}, firmware {plan.firmware_recorded or 'not recorded'}, "
        f"build {plan.build_env or 'not recorded'}",
        f"Gateway: {plan.gateway}, {plan.gateway_authorization.value.replace('_', ' ')}, "
        f"{plan.gateway_attempts} transmissions if it is not answered",
        f"Request: {plan.text}, {REQUEST_BYTES} B at most; answer: {answer}",
    ]
    if plan.estimate is None:
        lines.append("No airtime estimate: the region or the preset is outside the model.")
    else:
        lines.extend(estimate_lines(plan.estimate))
    return "\n".join(terminal_safe(line) for line in lines)


def estimate_json(estimate: DmEstimate) -> dict[str, object]:
    """Return the same as ``--json`` has it."""
    spent = estimate.spent_seconds
    return {
        "region": estimate.region,
        "preset": estimate.preset,
        "slot_ms": estimate.slot_ms,
        "cad_symbols": PATH_CAD_SYMBOLS,
        "timings": [
            {
                "links": timing.links,
                "deadline_typical": rounded(timing.deadline_typical),
                "deadline_worst_case": rounded(timing.deadline_worst_case),
            }
            for timing in estimate.timings
        ],
        "ledger": _ledger_json(estimate.ledger),
        "ledger_worst_case": _ledger_json(estimate.ledger_worst_case),
        "spent_seconds": None if spent is None else rounded(spent),
    }


def dm_plan_to_json(plan: DmPlan) -> dict[str, object]:
    """Return the ``--json`` document: plain data, floats rounded to 3 decimals, no key bytes.

    Args:
        plan: The plan to report.

    Returns:
        The document, ready for ``json.dumps``.
    """
    reading = plan.air_util_tx
    return {
        "dry_run": True,
        "sent": False,
        "node": plan.destination,
        "command": plan.command.value,
        **({"seed_target": plan.seed_target} if plan.seed_target else {}),
        "verdict": plan.verdict.value,
        "refusals": [finding_json(finding) for finding in plan.refusals],
        "notes": [finding_json(finding) for finding in plan.notes],
        "firmware": {"recorded": plan.firmware_recorded, "build_env": plan.build_env},
        "gateway": {
            "node": plan.gateway,
            "authorization": plan.gateway_authorization.value,
            "unanswered_attempts": plan.gateway_attempts,
        },
        "destination_air_util_tx": (
            None
            if reading is None
            else {
                "percent": rounded(reading.percent),
                "age_seconds": rounded(reading.age_seconds),
            }
        ),
        "requests": [
            {
                "text": plan.text,
                "request_bytes": REQUEST_BYTES,
                "reply_bytes": list(plan.reply.reply_bytes),
                "max_reply_packets": plan.reply.max_packets,
            }
        ],
        "estimate": None if plan.estimate is None else estimate_json(plan.estimate),
    }

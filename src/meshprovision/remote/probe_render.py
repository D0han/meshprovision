"""The text report and the ``--json`` document of a planned probe.

Pure, like :mod:`~meshprovision.remote.dm_render`, whose estimate it shares.
"""

from __future__ import annotations

from typing import Final

from meshprovision.remote.dm_render import ALLOWED_LINE, estimate_json, estimate_lines
from meshprovision.remote.plan_types import Verdict
from meshprovision.remote.probe_plan import (
    PORT_NAMES,
    Encryption,
    ProbeKind,
    ProbePacket,
    ProbePlan,
)
from meshprovision.remote.render import ESTIMATE_LINE, finding_json, finding_lines, rounded
from meshprovision.termsafe import terminal_safe

__all__ = ["KIND_NAMES", "probe_plan_to_json", "render_probe_text"]

KIND_NAMES: Final[dict[ProbeKind, str]] = {
    ProbeKind.NODE_INFO: "node info",
    ProbeKind.POSITION: "position",
    ProbeKind.TELEMETRY: "telemetry",
    ProbeKind.TRACE: "route",
    ProbeKind.VERSION: "!ver",
}
"""What a line calls a request."""


def _packet_line(packet: ProbePacket) -> str:
    key = "the node's key" if packet.encryption is Encryption.NODE_KEY else "the channel's key"
    wait = "" if packet.wait_seconds is None else f", up to {packet.wait_seconds:.0f} s"
    return (
        f"  {KIND_NAMES[packet.kind]:<10}{PORT_NAMES[packet.kind]:<17}{key:<18}"
        f"{packet.size.request_bytes:>4} B, answer {packet.size.reply_bytes} B{wait}"
    )


def render_probe_text(plan: ProbePlan, *, heading: str | None = None) -> str:
    """Return the report as text, without a trailing newline.

    Args:
        plan: The plan to report.
        heading: The first line, instead of the one of a dry run.

    Returns:
        The lines, each escaped, joined with newlines.
    """
    count = len(plan.packets)
    lines = [
        heading
        or f"Dry run of a probe of {plan.destination}: nothing was sent and no radio was "
        "contacted.",
        ESTIMATE_LINE,
        "",
        ALLOWED_LINE if plan.verdict is Verdict.ALLOWED else "Verdict: refused",
        *finding_lines("Refused:", plan.refusals),
        *finding_lines("Notes:", plan.notes),
        f"Requests, one packet each, sent to {plan.destination} only, one after the other "
        "(sizes are upper bounds):",
        *(_packet_line(packet) for packet in plan.packets),
        f"Gateway: {plan.gateway}, hop limit {plan.hop_limit}, {plan.gateway_attempts} "
        "transmissions of a request that is not acknowledged",
    ]
    if not plan.packets:
        lines.append("No request is left.")
    elif plan.estimate is None:
        lines.append("No airtime estimate: the region or the preset is outside the model.")
    else:
        lines.append(f"All {count} request(s) and answers together, the deadline of the slowest:")
        lines.extend(estimate_lines(plan.estimate))
    return "\n".join(terminal_safe(line) for line in lines)


def probe_plan_to_json(plan: ProbePlan) -> dict[str, object]:
    """Return the ``--json`` document of a dry run: plain data, no key bytes.

    Args:
        plan: The plan to report.
    """
    return {
        "dry_run": True,
        "sent": False,
        "node": plan.destination,
        "gateway": {"node": plan.gateway, "unanswered_attempts": plan.gateway_attempts},
        "hop_limit": plan.hop_limit,
        "verdict": plan.verdict.value,
        "refusals": [finding_json(finding) for finding in plan.refusals],
        "notes": [finding_json(finding) for finding in plan.notes],
        "requests": [
            {
                "kind": packet.kind.value,
                "port": PORT_NAMES[packet.kind],
                "encryption": packet.encryption.value,
                "request_bytes": packet.size.request_bytes,
                "reply_bytes": packet.size.reply_bytes,
                "wait_seconds": (
                    None if packet.wait_seconds is None else rounded(packet.wait_seconds)
                ),
            }
            for packet in plan.packets
        ],
        "estimate": None if plan.estimate is None else estimate_json(plan.estimate),
    }

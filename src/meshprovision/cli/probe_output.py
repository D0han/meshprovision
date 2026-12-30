"""Prints what a probe found out: a table of the requests, the answers, and what differs.

Names no transport and no send API, and only compares with the database row it is given
(``tests/unit/test_readonly_probe_boundary.py``). Everything a node answered may be hostile:
each line is escaped, and keys are shown as their digest only.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Final

from rich import box
from rich.table import Table

from meshprovision.coordinates import within_text
from meshprovision.crypto.redact import fingerprint
from meshprovision.dm.ask import MAX_RETRANSMIT
from meshprovision.dm.estimate import span_text
from meshprovision.dm.parse import device_facts
from meshprovision.learn.decide import PROOFS
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.probe.collect import Outcome, ProbeReply, ProbeResult, Trust
from meshprovision.probe.compare import Difference
from meshprovision.probe.messages import (
    MetricFacts,
    PositionFacts,
    RouteFacts,
    RouteHop,
    UserFacts,
)
from meshprovision.remote.plan_types import ProbeNoteCode
from meshprovision.remote.probe_plan import Encryption, ProbeKind, ProbePlan
from meshprovision.remote.probe_render import KIND_NAMES, probe_plan_to_json
from meshprovision.status.timefmt import isoformat_z
from meshprovision.termsafe import terminal_safe

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext

__all__ = [
    "conflict_json",
    "doubt_warning",
    "key_warning",
    "print_differences",
    "print_result",
    "result_json",
]

_OUTCOMES: Final[Mapping[Outcome, str]] = {
    Outcome.ANSWERED: "answered",
    Outcome.NO_ANSWER: "no answer",
    Outcome.REFUSED: "refused",
    Outcome.OTHER_KEY: "OTHER KEY",
    Outcome.NOT_SENT: "not sent",
}
_CHANNEL_ONLY: Final[str] = (
    "Channel key only: anybody with the channel's key could have sent it. That is normal for node "
    "info, position and route; firmware 2.8 signs the first two only when set to."
)
_SHOWN_NOTES: Final[frozenset[StrEnum]] = frozenset(
    {
        ProbeNoteCode.NODE_INFO_LEFT_OUT,
        ProbeNoteCode.VERSION_LEFT_OUT,
        ProbeNoteCode.KEY_NOT_CHECKED,
    }
)
"""The notes of the plan that explain the answers, or a missing one."""
_COULD_NOT_READ: Final[frozenset[str]] = frozenset({"NO_CHANNEL", "PKI_UNKNOWN_PUBKEY"})
"""What a node reports when it cannot decrypt a request (``ReliableRouter::sniffReceived``)."""
_COLUMNS: Final[Mapping[str, str]] = {
    "short_name": "short name",
    "long_name": "long name",
    "hw_model": "hardware",
    "role": "role",
    "gps_lat": "latitude",
    "gps_lon": "longitude",
    "gps_alt": "altitude",
    "firmware_version": "firmware",
    "build_env": "build",
    "bootloader_version": "bootloader",
}
"""What a line calls a column of the database."""

_FRESH_SECONDS: Final[int] = 600
"""A position that was so within this time of the answer is shown without its time."""

_WHY_SILENT: Final[Mapping[ProbeKind, str]] = {
    ProbeKind.NODE_INFO: (
        "a node sends its node info at most once in 12 hours to the same asker, not within 30 "
        "minutes of sending it to anybody, and not on a busy channel"
    ),
    ProbeKind.POSITION: "a node answers this at most every 3 minutes, and not at all without one",
    ProbeKind.TELEMETRY: "the answer may be lost",
    ProbeKind.TRACE: "the answer may be lost",
    ProbeKind.VERSION: "it answers only a sender whose key is one of its admin keys",
}
"""Why a node that confirmed a request may not answer it. From the firmware's source."""


def key_warning(node: NodeId, recorded: bytes, other: bytes) -> str:
    """Say what another key than the recorded one means, as ``mesh db scan`` does.

    Args:
        node: The node asked.
        recorded: The key the database has for it.
        other: The key an answer came under or named.
    """
    if key_derived_id(recorded) == node:
        why = "Its id derives from the database key, so this is another device using its id."
    else:
        why = (
            "It got a new key since, or another device uses its id (a clone). To tell, connect "
            "to the node itself and run `mesh adopt`."
        )
    return (
        f"KEY CONFLICT: an answer of {node.display} came with key {fingerprint(other)}, but the "
        f"database has {fingerprint(recorded)}. Nothing more was asked, nothing of it is taken "
        f"over, and the database is unchanged. {why}"
    )


def doubt_warning(node: NodeId, named: bytes, gateway: bytes, owner: NodeId | None) -> str:
    """Say what is wrong with the key a node info names for a node without a recorded one.

    Args:
        node: The node asked.
        named: The key its node info names.
        gateway: The key the gateway held for it before, empty for none.
        owner: Another node that has the named key on record, ``None`` when there is none.
    """
    start = f"KEY CONFLICT: the node info of {node.display} names key {fingerprint(named)}, "
    end = "Nothing of the answers is taken over, and the database is unchanged."
    if owner is None:
        return (
            f"{start}but the gateway has {fingerprint(gateway)} for it, and the database has none. "
            f"{end} Another device may use its id. To tell, connect to the node itself and run "
            "`mesh adopt`."
        )
    if key_derived_id(named) == node:
        why = (
            f"Its id derives from that key, so it may be {owner.display} under a new id: see "
            "`mesh db renumber`."
        )
    else:
        why = (
            f"Another device may use its id, or have a copy of {owner.display}'s key. To tell, "
            "connect to the node itself and run `mesh adopt`."
        )
    return f"{start}which is the recorded key of {owner.display}. {end} {why}"


def _values(reply: ProbeReply) -> dict[str, Any]:
    """Return what an answer says, as plain data."""
    facts = reply.facts
    if isinstance(facts, UserFacts):
        named = fingerprint(facts.public_key) if facts.public_key else None
        return {**facts.columns, "key_digest": named}
    if isinstance(facts, PositionFacts):
        return {
            "latitude": facts.latitude,
            "longitude": facts.longitude,
            "altitude": facts.altitude,
            "precision_bits": facts.precision_bits,
            "tolerance_m": None if facts.precision_bits is None else facts.tolerance_metres,
            "position_at": None if facts.time is None else _date(facts.time),
        }
    if isinstance(facts, MetricFacts):
        return {
            "battery_percent": facts.battery_percent,
            "is_powered": facts.is_powered,
            "voltage": facts.voltage,
            "channel_utilization": facts.channel_utilization,
            "air_util_tx": facts.air_util_tx,
            "uptime_seconds": facts.uptime_seconds,
        }
    if isinstance(facts, RouteFacts):
        return {"towards": _hops_json(facts.towards), "back": _hops_json(facts.back)}
    if reply.version is not None:
        return {"texts": [*reply.texts], "parsed": reply.version.to_json_dict()}
    return {}


def _date(seconds: int) -> str | None:
    return isoformat_z(datetime.fromtimestamp(seconds, tz=UTC))


def _hops_json(hops: Sequence[RouteHop]) -> list[dict[str, object]]:
    return [
        {"node": None if hop.node is None else f"!{hop.node:08x}", "snr": hop.snr} for hop in hops
    ]


def result_json(
    plan: ProbePlan,
    result: ProbeResult | None,
    differs: Sequence[Difference] = (),
    *,
    recorded: Mapping[str, object],
    conflict: Mapping[str, object] | None = None,
    reply_id: str | None = None,
) -> dict[str, object]:
    """Return the ``--json`` document of a probe with ``--transmit``.

    Args:
        plan: The plan it was sent by, or that refused it.
        result: What came, ``None`` when nothing was sent.
        differs: What the answers say that the row does not.
        recorded: What of it was written to the database, as keys of the document.
        conflict: What :func:`conflict_json` says of a key conflict, ``None`` without one.
        reply_id: The id of the stored answer to ``!ver``.
    """
    replies = () if result is None else result.replies
    return {
        **probe_plan_to_json(plan),
        "dry_run": False,
        "sent": any(reply.outcome is not Outcome.NOT_SENT for reply in replies),
        "answers": [_answer_json(reply) for reply in replies],
        "ignored": {} if result is None else dict(result.ignored),
        "key_conflict": conflict,
        "differs": [
            {
                "column": found.column,
                "recorded": found.recorded,
                "answered": found.answered,
                "kind": found.kind.value,
            }
            for found in differs
        ],
        "reply_id": reply_id,
        **recorded,
    }


def conflict_json(
    reason: str, answered: bytes, gateway: bytes, owner: NodeId | None
) -> dict[str, object]:
    """Return a key conflict as ``--json`` has it, keys as their digest.

    Args:
        reason: What contradicts what.
        answered: The key an answer came under or named.
        gateway: The key the gateway held for the node before, empty for none.
        owner: Another node that has the answered key on record.
    """
    return {
        "answered_key_digest": fingerprint(answered),
        "reason": reason,
        "gateway_key_digest": fingerprint(gateway) if gateway else None,
        "key_of_node": None if owner is None else owner.hex,
    }


def _answer_json(reply: ProbeReply) -> dict[str, object]:
    return {
        "kind": reply.kind.value,
        "outcome": reply.outcome.value,
        "reason": reply.reason or None,
        "is_acknowledged": reply.is_acknowledged,
        "trip_seconds": None if reply.trip_seconds is None else round(reply.trip_seconds, 1),
        "hops": reply.hops,
        "snr": reply.snr,
        "trust": None if reply.trust is None else reply.trust.value,
        "values": _values(reply),
    }


def _table(result: ProbeResult) -> Table:
    table = Table(box=box.SIMPLE_HEAVY, header_style="bold")
    for title in ("Asked for", "Outcome", "After", "Relays", "SNR", "Proof"):
        table.add_column(title)
    for reply in result.replies:
        table.add_row(
            KIND_NAMES[reply.kind],
            _OUTCOMES[reply.outcome],
            "-" if reply.trip_seconds is None else f"{reply.trip_seconds:.1f} s",
            "-" if reply.hops is None else str(reply.hops),
            "-" if reply.snr is None else f"{reply.snr:g}",
            "-" if reply.trust is None else PROOFS[reply.trust.value],
        )
    return table


def _unread(kind: ProbeKind, encryption: Encryption | None, reason: str) -> str:
    """Say what a node that could not decrypt a request lacks."""
    its_key = "it has no key or another key of this gateway"
    if encryption is Encryption.NODE_KEY or reason == "PKI_UNKNOWN_PUBKEY":
        return its_key
    lacks_channel = "it does not have the gateway's channel or its key"
    # The gateway encrypts telemetry by itself when it knows a key the database lacks.
    return f"{lacks_channel}, or {its_key}" if kind is ProbeKind.TELEMETRY else lacks_channel


def _why_not(reply: ProbeReply, encryption: Encryption | None) -> str:
    """Say in words why there is no answer; ``""`` for one that came."""
    name = KIND_NAMES[reply.kind]
    if reply.outcome is Outcome.NOT_SENT:
        return f"{name} was not asked for: {reply.reason}."
    if reply.outcome is Outcome.REFUSED:
        if reply.reason == "NO_RESPONSE":
            return f"{name}: the node got the request and has nothing to share (NO_RESPONSE)."
        if reply.is_acknowledged and reply.reason in _COULD_NOT_READ:
            lacks = _unread(reply.kind, encryption, reply.reason)
            return f"{name}: the node could not decrypt the request: {lacks} ({reply.reason})."
        by = "the node" if reply.is_acknowledged else "the gateway"
        return f"{name}: {by} reports {reply.reason}."
    if reply.outcome is not Outcome.NO_ANSWER:
        return ""
    if reply.is_acknowledged:
        return f"{name}: the node got the request and did not answer; {_WHY_SILENT[reply.kind]}."
    lost = " (MAX_RETRANSMIT)" if reply.reason == MAX_RETRANSMIT else ""
    return f"{name}: no answer and no acknowledgement{lost}."


def _answer_lines(reply: ProbeReply) -> list[str]:
    facts = reply.facts
    if isinstance(facts, UserFacts):
        return [", ".join(f"{_COLUMNS[name]} {value}" for name, value in facts.columns.items())]
    if isinstance(facts, PositionFacts):
        within = within_text(facts.tolerance_metres)
        near = (
            f", rounded by the node for privacy, to {within} ({facts.precision_bits} bits)"
            if within
            else ""
        )
        height = "" if facts.altitude is None else f", {facts.altitude} m"
        return [f"{facts.latitude:.5f}, {facts.longitude:.5f}{height}{near}{_age(facts, reply.at)}"]
    if isinstance(facts, MetricFacts):
        return [_metrics_line(facts)]
    if isinstance(facts, RouteFacts):
        return [
            f"{way}: {' -> '.join(map(_hop_text, hops))}"
            for way, hops in (("there", facts.towards), ("back", facts.back))
            if hops
        ]
    if reply.version is not None:
        stated = device_facts(reply.version)
        known = ", ".join(f"{_COLUMNS[name]} {value}" for name, value in stated.items())
        return [known] if known else [*reply.texts]
    return []


def _age(facts: PositionFacts, came: float | None) -> str:
    """Say from when a position is, unless that is about when the answer came."""
    if facts.time is None or came is None or abs(came - facts.time) < _FRESH_SECONDS:
        return ""
    try:
        at = datetime.fromtimestamp(facts.time, tz=UTC).astimezone()
    except (OverflowError, ValueError, OSError):
        return ", with no valid time"
    return f", from {at:%Y-%m-%d %H:%M} by the node's clock"


def _metrics_line(facts: MetricFacts) -> str:
    parts = ["external power"] if facts.is_powered else []
    if facts.battery_percent is not None:
        parts.append(f"battery {facts.battery_percent} %")
    if facts.voltage is not None:
        parts.append(f"{facts.voltage:.2f} V")
    if facts.channel_utilization is not None:
        parts.append(f"channel busy {facts.channel_utilization:.1f} %")
    if facts.air_util_tx is not None:
        parts.append(f"sends {facts.air_util_tx:.1f} % of the time")
    if facts.uptime_seconds is not None:
        parts.append(f"up for {span_text(facts.uptime_seconds)}")
    return ", ".join(parts) or "no value stated"


def _hop_text(hop: RouteHop) -> str:
    node = "unknown" if hop.node is None else f"!{hop.node:08x}"
    return node if hop.snr is None else f"{node} ({hop.snr:g} dB)"


def print_result(
    ctx: CliContext,
    name: str,
    plan: ProbePlan,
    result: ProbeResult,
    *,
    silence: str = "",
) -> None:
    """Print the answers for a person, on STDERR.

    Args:
        ctx: The shared CLI context.
        name: What to call the node.
        plan: The plan it was sent by.
        result: What the probe found out.
        silence: What it may mean that nothing came back, ``""`` for nothing to say.
    """
    ctx.info(f"{terminal_safe(name)} ({result.node.hex}), asked through {result.gateway.hex}:")
    ctx.err.print(_table(result), markup=False, highlight=False)
    if any(reply.trust is Trust.CHANNEL for reply in result.replies):
        ctx.info(_CHANNEL_ONLY)
    encryption = {packet.kind: packet.encryption for packet in plan.packets}
    for reply in result.replies:
        for line in _answer_lines(reply):
            ctx.info(f"{KIND_NAMES[reply.kind]}: {terminal_safe(line)}")
        if why := _why_not(reply, encryption.get(reply.kind)):
            ctx.info(terminal_safe(why))
    if silence:
        ctx.info(terminal_safe(silence))
    for note in plan.notes:
        if note.code in _SHOWN_NOTES:
            ctx.info(f"Note: {terminal_safe(note.message)}")


def print_differences(ctx: CliContext, differs: Sequence[Difference], new_key: bytes) -> None:
    """Print what differs from the database when nothing of it was written.

    Args:
        ctx: The shared CLI context.
        differs: What the answers say that the row does not.
        new_key: The key the node info names when the database has none, else empty.
    """
    if new_key:
        ctx.info(f"It names key {fingerprint(new_key)}; the database has none (not written).")
    for found in differs:
        ctx.info(_difference_line(found))


def _difference_line(found: Difference) -> str:
    within = within_text(found.tolerance_metres)
    return (
        f"differs from database: {_COLUMNS[found.column]} "
        f"{terminal_safe(found.recorded) or '(empty)'} -> {terminal_safe(found.answered)}"
        f"{f', {within}' if within else ''} (not written)"
    )

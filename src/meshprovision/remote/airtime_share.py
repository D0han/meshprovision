"""What may be sent in an hour: the charges of the airtime journal, and the share they leave.

The rules that the plan of an admin command (:mod:`~meshprovision.remote.dm_plan`) and that of
a probe (:mod:`~meshprovision.remote.probe_plan`) have in common. Pure: no file and no clock.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from meshprovision.remote.budget import MAX_REPLY_BYTES, TYPICAL_CW, WORST_CASE_CW
from meshprovision.remote.ledger import WINDOW_SECONDS, Ledger
from meshprovision.remote.plan_types import DmRefusalCode, Finding, NoteCode, RefusalCode

__all__ = [
    "AHEAD_REMEDY",
    "AirtimeCharge",
    "DmEstimate",
    "ReplyTiming",
    "in_order",
    "is_ahead",
    "journal_findings",
    "seconds_since_command",
    "share_findings",
    "spent_seconds",
    "with_charge",
]

_JOURNAL: Final[str] = "dm/airtime.json in the cache directory"
_DELETE_JOURNAL: Final[str] = "it can be deleted an hour after the last command"
AHEAD_REMEDY: Final[str] = (
    f"the airtime journal ({_JOURNAL}) has a command dated in the future, which counts until an "
    f"hour after that date; if the clock is right now, {_DELETE_JOURNAL}"
)
"""What to do about a charge dated in the future."""


@dataclass(frozen=True, slots=True)
class AirtimeCharge:
    """One command in the airtime journal.

    Attributes:
        time: When it was charged, in Unix seconds.
        node: The ``!hex`` label of the node it went to.
        relay_seconds: What one relay was charged for it.
    """

    time: float
    node: str
    relay_seconds: float


@dataclass(frozen=True, slots=True)
class ReplyTiming:
    """How long to wait for the first packet of the answer, for one link count.

    Attributes:
        links: The number of links to the node.
        deadline_typical: The deadline at ``TYPICAL_CW``.
        deadline_worst_case: The deadline at ``WORST_CASE_CW``.
    """

    links: int
    deadline_typical: float
    deadline_worst_case: float


@dataclass(frozen=True, slots=True)
class DmEstimate:
    """The modelled cost of the command.

    Attributes:
        region: The region.
        preset: The modem preset.
        slot_ms: The relays' assumed slot time.
        timings: One entry per link count the hop limit allows.
        ledger: The airtime at ``TYPICAL_CW``, which decides the verdict.
        ledger_worst_case: The airtime at ``WORST_CASE_CW``, shown only.
        spent_seconds: What the journal charges one relay for the last hour, or ``None``
            when it cannot be read.
    """

    region: str
    preset: str
    slot_ms: int
    timings: tuple[ReplyTiming, ...]
    ledger: Ledger
    ledger_worst_case: Ledger
    spent_seconds: float | None


def _age(charge: AirtimeCharge, now: float) -> float:
    """Return a charge's age; one from the future (a clock set back) counts as made now."""
    return max(0.0, now - charge.time)


def spent_seconds(journal: Sequence[AirtimeCharge], now: float) -> float:
    """Return what one relay was charged in the rolling hour before ``now``.

    Args:
        journal: The charges, to any node.
        now: The time, in Unix seconds.

    Returns:
        Seconds of airtime.
    """
    return sum((c.relay_seconds for c in journal if _age(c, now) < WINDOW_SECONDS), 0.0)


def seconds_since_command(journal: Sequence[AirtimeCharge], node: str, now: float) -> float | None:
    """Return how long ago the last command to ``node`` was charged.

    Args:
        journal: The charges.
        node: The node's ``!hex`` label.
        now: The time, in Unix seconds.

    Returns:
        Seconds, 0 or more, or ``None`` when the journal has none to it.
    """
    return min((_age(c, now) for c in journal if c.node == node), default=None)


def with_charge(
    journal: Sequence[AirtimeCharge], charge: AirtimeCharge
) -> tuple[AirtimeCharge, ...]:
    """Return the journal with one charge added, without those over an hour older than it.

    A charge is made before the command is sent and is never taken back.

    Args:
        journal: The charges so far.
        charge: The new one.

    Returns:
        A new journal.
    """
    kept = (c for c in journal if _age(c, charge.time) < WINDOW_SECONDS)
    return (*kept, charge)


def _over_share_finding(ledger: Ledger, budget: float) -> Finding:
    return Finding(
        RefusalCode.OVER_POLITE_SHARE,
        f"one relay would spend {ledger.relay_seconds:.2f} s of airtime on this command at "
        f"contention window {TYPICAL_CW}, over the polite share of {budget:.2f} s per rolling "
        "hour (a policy, not a legal limit).",
    )


def is_ahead(charge: AirtimeCharge, now: float) -> bool:
    """Whether a charge is dated in the future, as after a clock was set back."""
    return charge.time > now


def journal_findings(journal: Sequence[AirtimeCharge] | None) -> tuple[Finding, ...]:
    """Refuse on a journal that cannot be read, whatever the region and preset."""
    if journal is not None:
        return ()
    return (
        Finding(
            DmRefusalCode.BUDGET_SPENT,
            f"the airtime journal ({_JOURNAL}) cannot be read, so what the last hour's commands "
            f"cost is unknown; {_DELETE_JOURNAL}.",
        ),
    )


def share_findings(
    estimate: DmEstimate, *, ahead: bool, exempt: bool = False
) -> tuple[Finding, ...]:
    """Judge the command alone, then with what the last hour's commands left of the share.

    Args:
        estimate: The command's cost, and what was spent.
        ahead: The journal has a charge dated in the future.
        exempt: The share does not refuse this command; the notes still say what it costs.
    """
    ledger, worst, spent = estimate.ledger, estimate.ledger_worst_case, estimate.spent_seconds
    budget = ledger.budget_seconds
    if budget is None:
        return ()
    if not ledger.fits and not exempt:
        return (_over_share_finding(ledger, budget),)
    if spent is None:
        return ()
    findings = []
    if spent + ledger.relay_seconds > budget and not exempt:
        remedy = AHEAD_REMEDY if ahead else "wait until the older ones are an hour old"
        return (
            Finding(
                DmRefusalCode.BUDGET_SPENT,
                f"commands of the last hour cost one relay {spent:.2f} s and this one would "
                f"cost {ledger.relay_seconds:.2f} s, together over the polite share of "
                f"{budget:.2f} s per rolling hour; {remedy}.",
            ),
        )
    before = f" with the {spent:.2f} s of the last hour's commands" if spent else ""
    if spent + ledger.relay_largest_replies_seconds > budget:
        findings.append(
            Finding(
                NoteCode.LARGEST_REPLIES_OVER_SHARE,
                f"at the largest answer ({MAX_REPLY_BYTES} B a packet) one relay would spend "
                f"{ledger.relay_largest_replies_seconds:.2f} s on it at contention window "
                f"{TYPICAL_CW},{before} over the polite share.",
            )
        )
    if spent + worst.relay_seconds > budget:
        findings.append(
            Finding(
                NoteCode.WORST_CASE_OVER_SHARE,
                f"at contention window {WORST_CASE_CW} on every link (strong links, SNR 10 to "
                f"15 dB) one relay would spend {worst.relay_seconds:.2f} s on it,{before} over "
                "the polite share; this does not refuse the command.",
            )
        )
    return tuple(findings)


def in_order(findings: Sequence[Finding], order: Sequence[StrEnum]) -> tuple[Finding, ...]:
    """Return the findings whose code is in ``order``, by its order."""
    return tuple(
        sorted((f for f in findings if f.code in order), key=lambda f: order.index(f.code))
    )

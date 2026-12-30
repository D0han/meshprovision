"""An offline plan for one admin command sent to a node as a private message.

A node on the nightly fork obeys ``!ver``, ``!help``, ``!ota``, ``!directs``, ``!seed``,
``!seed stop`` and ``!install`` from a sender whose key is one of its admin keys. This module
says which rules refuse such a command, and what it would cost the relays: one request,
answered by one or more packets.
The facts, the timing model and most rules are those of :mod:`~meshprovision.remote.plan`;
what only ``!seed`` needs is in :mod:`~meshprovision.remote.dm_seed`, and what only
``!install`` does in :mod:`~meshprovision.remote.dm_install`.

What a relay pays is one budget over every gateway and target, since they share the relays.
The commands already sent are in the airtime journal, which the caller reads; the functions
on it here are pure (:func:`spent_seconds`, :func:`seconds_since_command`,
:func:`with_charge`).

Pure: nothing here talks to a device, reads a file or reads the clock. Every constant ends
with its class in brackets.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from meshprovision.dm.parse import DmCommand
from meshprovision.firmware import FirmwareOrigin, firmware_origin
from meshprovision.lora_ota import LoraOta, lora_ota_support
from meshprovision.remote.airtime_share import (
    AHEAD_REMEDY,
    AirtimeCharge,
    DmEstimate,
    ReplyTiming,
    in_order,
    is_ahead,
    journal_findings,
    seconds_since_command,
    share_findings,
    spent_seconds,
    with_charge,
)
from meshprovision.remote.budget import (
    HEADER_BYTES,
    MAX_LINKS,
    MAX_REPLY_BYTES,
    PKC_OVERHEAD_BYTES,
    PRESET_RADIO,
    TYPICAL_CW,
    WORST_CASE_CW,
    air_time_seconds,
    deadline_seconds,
    slot_ms,
)
from meshprovision.remote.dm_install import install_findings
from meshprovision.remote.dm_seed import seed_findings
from meshprovision.remote.dm_versions import record_hint
from meshprovision.remote.firmware import firmware_traits
from meshprovision.remote.ledger import command_ledger
from meshprovision.remote.plan import (
    MODELLED_REGION,
    PATH_CAD_SYMBOLS,
    _busy_findings,
    _gateway_findings,
    _key_fallback_note,
    _model_findings,
    _path_note,
    _validate_facts,
)
from meshprovision.remote.plan_types import (
    AirUtilReading,
    DmNoteCode,
    DmRefusalCode,
    Finding,
    GatewayAuthorization,
    InstallFacts,
    MeshFacts,
    NoteCode,
    RefusalCode,
    SeedFacts,
    Verdict,
)

__all__ = [
    "COMMAND_REPLIES",
    "DM_NOTE_ORDER",
    "DM_REFUSAL_ORDER",
    "LOAD_EXEMPT",
    "MESSAGE_FRAMING_BYTES",
    "MIN_COMMAND_GAP_SECONDS",
    "AirtimeCharge",
    "CommandReply",
    "DmEstimate",
    "DmInputs",
    "DmPlan",
    "ReplyTiming",
    "extra_pages",
    "extra_pages_seconds",
    "plan_dm",
    "seconds_since_command",
    "spent_seconds",
    "with_charge",
]

MIN_COMMAND_GAP_SECONDS: Final[int] = 60
"""The least time between two commands to one node. [policy]"""

LOAD_EXEMPT: Final[frozenset[DmCommand]] = frozenset({DmCommand.SEED_STOP})
"""The commands that neither the hour's share nor a busy node refuses, as they lower the
load. They are charged like the others. [policy:
``!seed stop`` ends 72 s of airtime an hour, and costs a few seconds once]"""

MAX_EXTRA_PAGES: Final[int] = 3
"""How many pages beyond the ones charged before sending are charged afterwards at most.
[policy: the node states how many it has, and one that states hundreds must not use up the
hour of every other node]"""

MESSAGE_FRAMING_BYTES: Final[int] = HEADER_BYTES + PKC_OVERHEAD_BYTES + 20
"""What a private message has on air besides its text (48): the header, the encryption, and
the other fields of ``Data``: port (2), the text's tag and length (3), ``request_id`` and
``reply_id`` (5 each), the bit field (2), rounded up. [model: an upper bound; only the texts
were captured, not the packets]"""


@dataclass(frozen=True, slots=True)
class CommandReply:
    """The answer a command is planned with.

    Attributes:
        reply_bytes: The on-air size of each packet expected.
        max_packets: The most packets assumed.
    """

    reply_bytes: tuple[int, ...]
    max_packets: int


def _reply(text_bytes: int, *, packets: int = 1, max_packets: int = 1) -> CommandReply:
    return CommandReply((text_bytes + MESSAGE_FRAMING_BYTES,) * packets, max_packets)


COMMAND_REPLIES: Final[Mapping[DmCommand, CommandReply]] = MappingProxyType(
    {
        DmCommand.VER: _reply(176),
        DmCommand.HELP: _reply(109),
        DmCommand.OTA: _reply(118),
        DmCommand.DIRECTS: _reply(151, packets=3, max_packets=3),
        DmCommand.SEED: _reply(MAX_REPLY_BYTES - MESSAGE_FRAMING_BYTES),
        DmCommand.SEED_STOP: _reply(MAX_REPLY_BYTES - MESSAGE_FRAMING_BYTES),
        DmCommand.INSTALL: _reply(61),
    }
)
"""What each command's answer is charged as. ``directs`` lists the direct neighbours in pages,
as many as it needs: two were captured, of 151 B and 59 B for eight neighbours. How many come
is known only afterwards and a charge is never lowered, so the most assumed are charged, each
as the larger one; of any beyond those, some are charged afterwards
(:func:`extra_pages`). The answers to ``seed`` and ``seed-stop`` are at most about 80 B, but the
result of a transfer may come right after one, so each is charged as the largest packet there is.
The answer to ``install`` is charged as the longest one in the fork's source.
[measured: the texts of real answers over the air from *-tiny-router*
builds, versions 2.8.4.2612262108 and 2.8.4.2612281054; the largest seen of each. policy: three
pages at most, an assumption: the full page captured held six neighbours, so a node with more
than about 18 would send a fourth]"""

DM_REFUSAL_ORDER: Final[tuple[RefusalCode | DmRefusalCode, ...]] = (
    RefusalCode.NOT_IN_DATABASE,
    RefusalCode.ARCHIVED,
    RefusalCode.NOT_TEMPLATE_MANAGED,
    DmRefusalCode.NOT_A_FORK_BUILD,
    DmRefusalCode.NO_LORA_OTA,
    DmRefusalCode.TARGET_KEY_UNKNOWN,
    DmRefusalCode.TARGET_IS_NODE,
    DmRefusalCode.TARGET_NOT_IN_DATABASE,
    DmRefusalCode.TARGET_NO_LORA_OTA,
    DmRefusalCode.BUILD_MISMATCH,
    DmRefusalCode.SAME_VERSION,
    DmRefusalCode.SEED_ACTIVE,
    DmRefusalCode.NO_FRESH_OTA_REPLY,
    DmRefusalCode.NOT_READY_TO_INSTALL,
    DmRefusalCode.INSTALL_RECENT,
    RefusalCode.REGION_NOT_MODELLED,
    RefusalCode.PRESET_NOT_MODELLED,
    RefusalCode.OVERRIDE_DUTY_CYCLE,
    RefusalCode.GATEWAY_IS_DESTINATION,
    RefusalCode.GATEWAY_NOT_IN_DATABASE,
    RefusalCode.GATEWAY_KEY_UNKNOWN,
    RefusalCode.GATEWAY_NOT_AUTHORIZED,
    RefusalCode.DESTINATION_BUSY,
    RefusalCode.OVER_POLITE_SHARE,
    DmRefusalCode.BUDGET_SPENT,
    DmRefusalCode.TOO_SOON,
)
"""Every refusal of this plan, in report order."""

DM_NOTE_ORDER: Final[tuple[NoteCode | DmNoteCode, ...]] = (
    NoteCode.PATH_UNKNOWN,
    NoteCode.GATEWAY_ASSUMED,
    NoteCode.ADMIN_KEY_FALLBACK,
    NoteCode.TWO_FREQUENCY_SLOTS,
    NoteCode.BUSY_UNKNOWN,
    DmNoteCode.ANSWER_NOT_SEEN,
    DmNoteCode.PAGE_COUNT_UNKNOWN,
    DmNoteCode.IMAGE_OLDER,
    DmNoteCode.IMAGE_SAME,
    DmNoteCode.IMAGE_AGE_UNKNOWN,
    DmNoteCode.SEED_AIRTIME,
    DmNoteCode.TARGET_NOT_LISTED,
    DmNoteCode.TARGET_IS_GATEWAY,
    DmNoteCode.INSTALL_REBOOTS,
    NoteCode.LARGEST_REPLIES_OVER_SHARE,
    NoteCode.WORST_CASE_OVER_SHARE,
)
"""Every note of this plan, in report order."""


@dataclass(frozen=True, slots=True)
class DmInputs(MeshFacts):
    """Everything :func:`plan_dm` needs, as plain facts; the gateway is required.

    Attributes:
        command: The command to send.
        build_env: The node's recorded firmware build, or ``""``.
        journal: The charges in the airtime journal, or ``None`` when it cannot be read.
        now: The time, in Unix seconds.
        seed: For ``seed`` only, the receiving node and the transfers noted.
        install: For ``install`` only, the node's last answer to ``!ota`` and the installs noted.
    """

    command: DmCommand
    build_env: str
    journal: tuple[AirtimeCharge, ...] | None
    now: float
    seed: SeedFacts | None = None
    install: InstallFacts | None = None

    @property
    def seed_target(self) -> str:
        """The label of the node ``seed`` names, ``""`` for another command."""
        return self.seed.target.label if self.seed and self.command is DmCommand.SEED else ""

    @property
    def text(self) -> str:
        """The message the command is sent as."""
        return f"{self.command.text} {self.seed_target}".rstrip()


@dataclass(frozen=True, slots=True)
class DmPlan:
    """The offline plan of one admin command.

    Attributes:
        destination: The node's ``!hex`` label.
        gateway: The gateway's label.
        command: The command.
        text: The message it is sent as.
        seed_target: The label of the node ``seed`` names, ``""`` for another command.
        firmware_recorded: The node's recorded firmware version, or ``""``.
        build_env: The node's recorded firmware build, or ``""``.
        gateway_authorization: What the database says about the gateway's key.
        gateway_attempts: The gateway's transmissions of an unanswered request.
        air_util_tx: The node's last-known transmit air utilisation, if any.
        reply: The answer it is planned with.
        refusals: The refusals, in :data:`DM_REFUSAL_ORDER`.
        notes: The notes, in :data:`DM_NOTE_ORDER`.
        estimate: The modelled cost, or ``None`` when the region or preset is outside the
            model.
    """

    destination: str
    gateway: str
    command: DmCommand
    text: str
    seed_target: str
    firmware_recorded: str
    build_env: str
    gateway_authorization: GatewayAuthorization
    gateway_attempts: int
    air_util_tx: AirUtilReading | None
    reply: CommandReply
    refusals: tuple[Finding, ...]
    notes: tuple[Finding, ...]
    estimate: DmEstimate | None

    @property
    def verdict(self) -> Verdict:
        """``REFUSED`` when any refusal stands, else ``ALLOWED``."""
        return Verdict.REFUSED if self.refusals else Verdict.ALLOWED


def extra_pages(plan: DmPlan, pages: int) -> int:
    """Return how many pages of an answer to charge on top of the ones charged before sending.

    Args:
        plan: The plan whose cost was charged.
        pages: How many pages the node says its answer has.

    Returns:
        Their number, :data:`MAX_EXTRA_PAGES` at most.
    """
    return min(max(0, pages - len(plan.reply.reply_bytes)), MAX_EXTRA_PAGES)


def extra_pages_seconds(plan: DmPlan, pages: int) -> float:
    """Return what one relay is charged for the :func:`extra_pages` of an answer.

    Args:
        plan: The plan whose cost was charged.
        pages: How many pages the node says its answer has.

    Returns:
        Seconds of airtime, at the size and contention window the others were charged at.
    """
    if plan.estimate is None:
        return 0.0
    page = air_time_seconds(plan.estimate.preset, max(plan.reply.reply_bytes))
    return extra_pages(plan, pages) * page * plan.estimate.ledger.spurious_factor


def _fork_finding(node: str, firmware: str) -> Finding | None:
    origin = firmware_origin(firmware)
    if origin is FirmwareOrigin.FORK:
        return None
    if origin is FirmwareOrigin.UPSTREAM:
        message = (
            f"{node} runs the upstream firmware {firmware} (last recorded), not a build of the "
            "nightly fork: it would only show the command to a person as a message."
        )
    else:
        message = (
            f"the database does not say that {node} runs a build of the nightly fork "
            f"({firmware or 'none recorded'}), and only those answer commands; "
            f"{record_hint(node)}."
        )
    return Finding(DmRefusalCode.NOT_A_FORK_BUILD, message)


def _ota_finding(node: str, build_env: str, support: LoraOta | None) -> Finding | None:
    if support in (LoraOta.NODE, LoraOta.HUB):
        return None
    if support is None:
        message = (
            f"the database records no firmware build for {node}, so whether it has LoRaOTA is "
            f"unknown; {record_hint(node)}."
        )
    else:
        message = f"{node}'s recorded build {build_env} has no LoRaOTA."
    return Finding(DmRefusalCode.NO_LORA_OTA, message)


def _destination_findings(inputs: DmInputs) -> tuple[Finding, ...]:
    dest = inputs.destination
    node = dest.label
    if not dest.found:
        return (
            Finding(
                RefusalCode.NOT_IN_DATABASE,
                f"{node} is not in the database; mesh only plans commands to nodes it manages.",
            ),
        )
    findings: list[Finding | None] = []
    if dest.archived:
        findings.append(Finding(RefusalCode.ARCHIVED, f"{node} is archived in the database."))
    if not dest.template_managed:
        findings.append(
            Finding(
                RefusalCode.NOT_TEMPLATE_MANAGED,
                f"{node} is not template-managed; a node obeys only its admins, so mesh only "
                "plans commands to nodes enrolled with `mesh provision --enroll`.",
            )
        )
    support = lora_ota_support(inputs.build_env)
    fork = _fork_finding(node, dest.firmware)
    findings.append(fork)
    if inputs.command in (DmCommand.OTA, DmCommand.SEED, DmCommand.INSTALL):
        findings.append(_ota_finding(node, inputs.build_env, support))
    if not dest.key_recorded:
        findings.append(
            Finding(
                DmRefusalCode.TARGET_KEY_UNKNOWN,
                f"the database records no public key for {node}, and a command is encrypted to "
                "it; `mesh adopt` or `mesh provision` records it over a local link.",
            )
        )
    if fork is None:
        findings.extend(_answer_notes(inputs, support))
    return tuple(finding for finding in findings if finding is not None)


def _answer_notes(inputs: DmInputs, support: LoraOta | None) -> list[Finding]:
    """What is not certain about the answer of a node that does run the fork."""
    node = inputs.destination.label
    findings = []
    if not firmware_traits(inputs.destination.firmware).admin_key_fallback:
        findings.append(_key_fallback_note(node))
    if support is not LoraOta.NODE:
        build = f"{node}'s is {inputs.build_env}" if inputs.build_env else "no build is recorded"
        findings.append(
            Finding(
                DmNoteCode.ANSWER_NOT_SEEN,
                f"only *-tiny-router* builds were seen to answer !{inputs.command.value} so far "
                f"({build}): another build may not answer, or answer at another length.",
            )
        )
    reply = COMMAND_REPLIES[inputs.command]
    if reply.max_packets > 1:
        findings.append(
            Finding(
                DmNoteCode.PAGE_COUNT_UNKNOWN,
                f"the answer has as many pages as {node} needs for its direct neighbours: "
                f"{len(reply.reply_bytes)} are charged, and a node with many neighbours may "
                "send more.",
            )
        )
    return findings


def _gap_findings(inputs: DmInputs) -> tuple[Finding, ...]:
    node = inputs.destination.label
    since = seconds_since_command(inputs.journal or (), node, inputs.now)
    if since is None or since >= MIN_COMMAND_GAP_SECONDS:
        return ()
    if any(c.node == node and is_ahead(c, inputs.now) for c in inputs.journal or ()):
        return (
            Finding(
                DmRefusalCode.TOO_SOON,
                f"when the last command to {node} was sent is not certain; {AHEAD_REMEDY}.",
            ),
        )
    return (
        Finding(
            DmRefusalCode.TOO_SOON,
            f"the last command to {node} was under {MIN_COMMAND_GAP_SECONDS} s ago; its answer "
            f"may still be on the way. Wait {math.ceil(MIN_COMMAND_GAP_SECONDS - since)} s.",
        ),
    )


def _estimate(inputs: DmInputs, preset: str, attempts: int) -> DmEstimate:
    slot = slot_ms(preset, PATH_CAD_SYMBOLS)
    reply = COMMAND_REPLIES[inputs.command]
    typical, worst = (
        command_ledger(
            preset,
            inputs.region,
            reply.reply_bytes,
            max_replies=reply.max_packets,
            slot_ms=slot,
            cw=cw,
            gateway_attempts=attempts,
        )
        for cw in (TYPICAL_CW, WORST_CASE_CW)
    )
    return DmEstimate(
        region=inputs.region,
        preset=preset,
        slot_ms=slot,
        timings=tuple(
            ReplyTiming(
                links=links,
                deadline_typical=deadline_seconds(preset, links, slot_ms=slot, cw=TYPICAL_CW),
                deadline_worst_case=deadline_seconds(preset, links, slot_ms=slot, cw=WORST_CASE_CW),
            )
            for links in range(1, min(inputs.hop_limit + 1, MAX_LINKS) + 1)
        ),
        ledger=typical,
        ledger_worst_case=worst,
        spent_seconds=(
            None if inputs.journal is None else spent_seconds(inputs.journal, inputs.now)
        ),
    )


def plan_dm(inputs: DmInputs) -> DmPlan:
    """Plan one admin command from plain facts, sending nothing.

    Args:
        inputs: The facts about the node, the gateway, the template and the journal.

    Returns:
        The plan: refusals, notes and the modelled cost.

    Raises:
        ValueError: If an input is out of range or there is no gateway (a programming error,
            not a refusal).
    """
    _validate_facts(inputs)
    if inputs.gateway is None:
        raise ValueError("a command must have a gateway")
    if inputs.command is DmCommand.SEED and inputs.seed is None:
        raise ValueError("seed must have a target")
    if inputs.command is DmCommand.INSTALL and inputs.install is None:
        raise ValueError("install must have its facts")
    dest = inputs.destination
    region_ok = inputs.region == MODELLED_REGION
    authorization, attempts, gateway_findings = _gateway_findings(inputs)
    findings = [
        *_destination_findings(inputs),
        *_model_findings(inputs),
        *gateway_findings,
        *_busy_findings(dest, region_ok=region_ok),
        *_gap_findings(inputs),
        *journal_findings(inputs.journal),
    ]
    if inputs.seed is not None and inputs.command is DmCommand.SEED:
        findings.extend(
            seed_findings(dest, inputs.build_env, inputs.gateway.label, inputs.seed, inputs.now)
        )
    if inputs.install is not None and inputs.command is DmCommand.INSTALL:
        findings.extend(
            install_findings(dest.label, inputs.gateway.label, inputs.install, inputs.now)
        )
    exempt = inputs.command in LOAD_EXEMPT
    if exempt:
        findings = [f for f in findings if f.code is not RefusalCode.DESTINATION_BUSY]
    estimate = None
    if region_ok and inputs.preset is not None and inputs.preset in PRESET_RADIO:
        estimate = _estimate(inputs, inputs.preset, attempts)
        ahead = any(is_ahead(charge, inputs.now) for charge in inputs.journal or ())
        findings.extend(share_findings(estimate, ahead=ahead, exempt=exempt))
        findings.append(_path_note(inputs, len(estimate.timings), shown="deadlines"))
    return DmPlan(
        destination=dest.label,
        gateway=inputs.gateway.label,
        command=inputs.command,
        text=inputs.text,
        seed_target=inputs.seed_target,
        firmware_recorded=dest.firmware,
        build_env=inputs.build_env,
        gateway_authorization=authorization,
        gateway_attempts=attempts,
        air_util_tx=dest.air_util_tx,
        reply=COMMAND_REPLIES[inputs.command],
        refusals=in_order(findings, DM_REFUSAL_ORDER),
        notes=in_order(findings, DM_NOTE_ORDER),
        estimate=estimate,
    )

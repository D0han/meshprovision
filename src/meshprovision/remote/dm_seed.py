"""The offline rules of ``!seed``: may a node send the image it holds to a neighbour.

``!seed ID`` makes a node of the nightly fork send the image it holds over LoRa, for hours
to days. That takes twice the airtime this tool allows its own commands, so it is a narrow,
stated exception: one transfer at a time, and only one that can succeed as far as the
database tells. The rules of every command (:mod:`~meshprovision.remote.dm_plan`) apply too.

Pure: nothing here talks to a device, reads a file or reads the clock. Every constant ends
with its class in brackets.
"""

from __future__ import annotations

from typing import Final

from meshprovision.lora_ota import LoraOta, lora_ota_support
from meshprovision.remote.budget import HOUR_SECONDS
from meshprovision.remote.dm_versions import seed_version_findings
from meshprovision.remote.plan_types import (
    Destination,
    DirectsList,
    DmNoteCode,
    DmRefusalCode,
    Finding,
    SeedFacts,
    SeedNote,
    SeedTarget,
)

__all__ = [
    "DIRECTS_MAX_AGE_SECONDS",
    "SEED_DUTY_PERCENT",
    "SEED_SECONDS_PER_HOUR",
    "record_hint",
    "seed_findings",
]

SEED_DUTY_PERCENT: Final[int] = 2
"""The share of the time a sending node transmits. [measured: ``!seed duty 2.0%`` in answers to
``!ota``, and ``at 2% airtime`` in the one to ``!seed``]"""

SEED_SECONDS_PER_HOUR: Final[int] = HOUR_SECONDS * SEED_DUTY_PERCENT // 100
"""The same in seconds of an hour (72). [derived]"""

DIRECTS_MAX_AGE_SECONDS: Final[int] = 24 * HOUR_SECONDS
"""How old a list of neighbours may be to warn by it. [source: the fork, ``DIRECTS_MAX_AGE_SECS``;
a node not heard for that long is no direct neighbour any more]"""

_NOTES_FILE: Final[str] = "dm/seeds.json in the cache directory"
_MINUTE: Final[int] = 60


def record_hint(node: str) -> str:
    """Say how to record what a node runs.

    Args:
        node: The node's ``!hex`` label.

    Returns:
        The end of a sentence.
    """
    return (
        f"record it first with `mesh dm import {node.removeprefix('!')} ver FILE --record`, from "
        "an answer you got in the phone app, or with `mesh adopt`"
    )


def _target_findings(target: SeedTarget) -> list[Finding]:
    """Refuse a target the database does not have, or whose build cannot receive an image."""
    if not target.found or target.archived:
        state = "is archived in" if target.found else "is not in"
        message = f"{target.label} {state} the database, so what it runs is unknown."
        return [Finding(DmRefusalCode.TARGET_NOT_IN_DATABASE, message)]
    support = lora_ota_support(target.build_env)
    if support is LoraOta.NODE:
        return []
    if support is None:
        message = (
            f"the database records no firmware build for {target.label}, so whether it can "
            f"receive an image is unknown; {record_hint(target.label)}."
        )
    else:
        message = (
            f"{target.label}'s recorded build {target.build_env} cannot be updated over LoRa: "
            "only *-tiny-router* builds can."
        )
    return [Finding(DmRefusalCode.TARGET_NO_LORA_OTA, message)]


def _pair_findings(sender: Destination, build_env: str, target: SeedTarget) -> list[Finding]:
    """Refuse two nodes between which a transfer is useless, by what is recorded of both."""
    findings = []
    builds = build_env.strip(), target.build_env.strip()
    if all(builds) and builds[0] != builds[1]:
        findings.append(
            Finding(
                DmRefusalCode.BUILD_MISMATCH,
                f"{sender.label} runs the build {builds[0]} and {target.label} {builds[1]}: an "
                "image fits only the build it was made for.",
            )
        )
    versions = sender.firmware.strip(), target.firmware.strip()
    if all(versions) and versions[0] == versions[1]:
        findings.append(
            Finding(
                DmRefusalCode.SAME_VERSION,
                f"both nodes run {versions[0]} (last recorded). mesh cannot see which version "
                f"the image {sender.label} holds is, and takes it for that one: there would be "
                "nothing to send.",
            )
        )
    return findings


def _ago(then: float, now: float) -> str:
    minutes = int(max(0.0, now - then)) // _MINUTE
    return f"{minutes} min ago" if minutes < _MINUTE else f"{minutes // _MINUTE} h ago"


def _transfer_findings(
    node: str, notes: tuple[SeedNote, ...] | None, now: float
) -> tuple[Finding, ...]:
    """Refuse a second transfer, whichever node sends the first: they share the channel."""
    if notes is None:
        message = (
            f"the notes of transfers ({_NOTES_FILE}) cannot be read, so whether one is running "
            "is unknown; delete the file if you know that none is."
        )
    elif notes:
        note = next((n for n in notes if n.node == node), notes[0])
        sender = note.node.removeprefix("!")
        if note.state == "busy":
            message = (
                f"{note.node} was asked {_ago(note.asked_at, now)} to send an image and answered "
                "that it was busy, so another transfer may be running, and mesh allows one at a "
                "time. That is over for mesh once a stored answer to "
                f"`mesh dm ask {sender} ota --gateway GW --transmit` shows no transfer. If the "
                f"node is gone for good, delete {_NOTES_FILE}."
            )
            return (Finding(DmRefusalCode.SEED_ACTIVE, message),)
        message = (
            f"{note.node} was asked to send the image it holds to {note.target} "
            f"{_ago(note.asked_at, now)}, and mesh allows one transfer at a time. It is over for "
            "mesh once a stored answer to "
            f"`mesh dm ask {sender} ota --gateway GW --transmit` says verified, or names another "
            f"end, for {note.version or 'the version noted'}, once {note.node} wrote its result "
            "to a gateway that mesh listened on, or once "
            f"`mesh dm seed-stop {sender} --gateway GW --transmit` is answered with OK seed "
            "stopped or NO seed running. If the "
            f"node is gone for good, delete {_NOTES_FILE}."
        )
    else:
        return ()
    return (Finding(DmRefusalCode.SEED_ACTIVE, message),)


def _exception_notes(node: str, gateway: str, target: str) -> list[Finding]:
    """State what the transfer costs, how to end it, and what mesh cannot check."""
    ids = node.removeprefix("!"), gateway.removeprefix("!")
    findings = [
        Finding(
            DmNoteCode.SEED_AIRTIME,
            f"{node} will transmit {SEED_DUTY_PERCENT} % of the time, {SEED_SECONDS_PER_HOUR} s "
            "per hour, for hours to days, also when mesh is not running. That is twice what "
            "this tool allows its own commands: a documented exception, which the airtime "
            f"journal does not count. {target} must be a direct neighbour of {node}, which only "
            f"{node} knows for sure (`mesh dm ask {ids[0]} directs` lists them). To end it: "
            f"`mesh dm seed-stop {ids[0]} --gateway {ids[1]} --transmit`, with the options that "
            "reach the gateway.",
        )
    ]
    if target == gateway:
        findings.append(
            Finding(
                DmNoteCode.TARGET_IS_GATEWAY,
                f"{target} is also the gateway: it receives the image over the radio while it "
                "serves mesh, and will be gone for a while when you install it.",
            )
        )
    return findings


def _directs_findings(
    node: str, gateway: str, target: str, directs: DirectsList | None, now: float
) -> tuple[Finding, ...]:
    """Warn when the node's own list of neighbours does not have the target.

    No refusal: the list can be out of date, and the node has the last word.
    """
    if directs is None or target in directs.nodes:
        return ()
    if now - directs.stored_at > DIRECTS_MAX_AGE_SECONDS:
        return ()
    ids = node.removeprefix("!"), gateway.removeprefix("!")
    message = (
        f"{target} is not in the list of direct neighbours of {node}, stored "
        f"{_ago(directs.stored_at, now)}. A node refuses (NOT DIRECT) to send an image to one "
        "that is not its direct neighbour. The list can be out of date, so mesh does not refuse "
        f"it. To get a new one: `mesh dm ask {ids[0]} directs --gateway {ids[1]} --transmit`, "
        "with the options that reach the gateway."
    )
    return (Finding(DmNoteCode.TARGET_NOT_LISTED, message),)


def seed_findings(
    sender: Destination, build_env: str, gateway: str, facts: SeedFacts, now: float
) -> tuple[Finding, ...]:
    """Judge a transfer by what is recorded of both nodes.

    Args:
        sender: The node that is to send the image it holds.
        build_env: Its recorded firmware build, or ``""``.
        gateway: The gateway's ``!hex`` label.
        facts: The receiving node, and the transfers not known to be over.
        now: The time, in Unix seconds.

    Returns:
        The refusals and notes, in no particular order.
    """
    target = facts.target
    transfers = _transfer_findings(sender.label, facts.notes, now)
    if target.label == sender.label:
        message = f"{target.label} cannot send an image to itself."
        return (Finding(DmRefusalCode.TARGET_IS_NODE, message), *transfers)
    pair = _pair_findings(sender, build_env, target) if sender.found else []
    # Nothing to compare without both rows, and one version recorded for both is refused.
    is_compared = (
        sender.found
        and target.found
        and all(finding.code is not DmRefusalCode.SAME_VERSION for finding in pair)
    )
    versions = (
        seed_version_findings(sender.label, target.label, gateway, facts.holds, facts.runs, now)
        if is_compared
        else ()
    )
    return (
        *_target_findings(target),
        *pair,
        *versions,
        *transfers,
        *_exception_notes(sender.label, gateway, target.label),
        *_directs_findings(sender.label, gateway, target.label, facts.directs, now),
    )

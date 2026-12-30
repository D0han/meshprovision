"""An offline plan for ``mesh probe``: a few questions to one node, one packet each.

A probe asks a node for what every Meshtastic firmware answers by itself: its node info, its
position, its device metrics, on request the route to it, and for a build with LoRaOTA the
version by ``!ver``. None of them is an admin message and none changes a setting. The rules
and the timing model are those of :mod:`~meshprovision.remote.dm_plan`; only ``!ver`` needs a
node that counts the gateway as an admin, so what refuses only that leaves the rest standing.

How a request is encrypted is not a choice: the firmware refuses to encrypt node info,
position and traceroute requests to a node's key (``wouldEncryptWithPKC``, ``Router.cpp`` of
2.8.4), so these go out with the key of the primary channel. Telemetry and ``!ver`` are
encrypted to the recorded key.

The whole probe is one charge in the airtime journal.

Pure: nothing here talks to a device, reads a file or reads the clock. Every constant ends
with its class in brackets.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from meshprovision.dm.parse import DmCommand
from meshprovision.lora_ota import LoraOta, lora_ota_support
from meshprovision.remote.airtime_share import (
    DmEstimate,
    ReplyTiming,
    in_order,
    is_ahead,
    journal_findings,
    share_findings,
    spent_seconds,
)
from meshprovision.remote.budget import (
    MAX_LINKS,
    MAX_REPLY_BYTES,
    PRESET_RADIO,
    REQUEST_BYTES,
    TYPICAL_CW,
    WORST_CASE_CW,
    air_time_seconds,
    deadline_seconds,
    relay_budget_seconds,
    slot_ms,
)
from meshprovision.remote.dm_plan import (
    COMMAND_REPLIES,
    DM_NOTE_ORDER,
    DmInputs,
    DmPlan,
    plan_dm,
)
from meshprovision.remote.ledger import Ledger, firmware_spurious_factor
from meshprovision.remote.plan import MODELLED_REGION, PATH_CAD_SYMBOLS
from meshprovision.remote.plan_types import (
    DmLiveRefusalCode,
    DmNoteCode,
    DmRefusalCode,
    Finding,
    NoteCode,
    ProbeNoteCode,
    ProbeRefusalCode,
    RefusalCode,
    Verdict,
)

__all__ = [
    "PACKET_SIZES",
    "PORT_NAMES",
    "PROBE_NOTE_ORDER",
    "PROBE_REFUSAL_ORDER",
    "Encryption",
    "PacketSize",
    "ProbeKind",
    "ProbePacket",
    "ProbePlan",
    "plan_probe",
]


class ProbeKind(StrEnum):
    """What one request asks for; declaration order is sending order.

    Node info comes first, since it shows whether the node still has the recorded key, and
    ``!ver`` last, since its answer is the longest.
    """

    NODE_INFO = "node_info"
    POSITION = "position"
    TELEMETRY = "telemetry"
    TRACE = "trace"
    VERSION = "version"


PORT_NAMES: Final[Mapping[ProbeKind, str]] = MappingProxyType(
    {
        ProbeKind.NODE_INFO: "NODEINFO_APP",
        ProbeKind.POSITION: "POSITION_APP",
        ProbeKind.TELEMETRY: "TELEMETRY_APP",
        ProbeKind.TRACE: "TRACEROUTE_APP",
        ProbeKind.VERSION: "TEXT_MESSAGE_APP",
    }
)
"""The port each request goes to, and its answer comes on. [source: ``portnums.proto``]"""


class Encryption(StrEnum):
    """Whose key a request is encrypted with."""

    CHANNEL = "channel"  # the primary channel's: everybody on it can read it
    NODE_KEY = "node_key"  # the key recorded for the asked node


@dataclass(frozen=True, slots=True)
class PacketSize:
    """The on-air size a request and its answer are charged at."""

    request_bytes: int
    reply_bytes: int


PACKET_SIZES: Final[Mapping[ProbeKind, PacketSize]] = MappingProxyType(
    {
        ProbeKind.NODE_INFO: PacketSize(205, 220),
        ProbeKind.POSITION: PacketSize(105, 170),
        ProbeKind.TELEMETRY: PacketSize(80, 85),
        ProbeKind.TRACE: PacketSize(75, 125),
        ProbeKind.VERSION: PacketSize(REQUEST_BYTES, COMMAND_REPLIES[DmCommand.VER].reply_bytes[0]),
    }
)
"""What each request and its answer are charged at. Counted from the message definitions, with
every field a firmware fills in: the header (16), the fields of ``Data`` around the payload (up
to 17), and either the encryption to a key (12) or the signature firmware 2.8 puts on node info
and positions (66). Traceroute grows by 5 B a hop and direction; both are charged at seven hops.
[model: an upper bound; no packet was captured]"""

_REFUSES_ONLY_VERSION: Final[frozenset[StrEnum]] = frozenset(
    {
        RefusalCode.NOT_TEMPLATE_MANAGED,
        RefusalCode.GATEWAY_NOT_AUTHORIZED,
        DmRefusalCode.NOT_A_FORK_BUILD,
        DmRefusalCode.TARGET_KEY_UNKNOWN,
    }
)
"""What refuses ``!ver`` and says nothing against the other requests. [policy]"""

_ONLY_FOR_VERSION: Final[frozenset[StrEnum]] = frozenset(
    {NoteCode.ADMIN_KEY_FALLBACK, DmNoteCode.ANSWER_NOT_SEEN}
)
"""The notes that are about ``!ver`` alone. [policy]"""

_JUDGED_HERE: Final[frozenset[StrEnum]] = frozenset(
    {
        RefusalCode.OVER_POLITE_SHARE,
        DmRefusalCode.BUDGET_SPENT,
        NoteCode.LARGEST_REPLIES_OVER_SHARE,
        NoteCode.WORST_CASE_OVER_SHARE,
    }
)
"""What depends on the cost, which is that of all requests together. [policy]"""

_LEFT_OUT: Final[frozenset[StrEnum]] = frozenset(
    {ProbeNoteCode.NODE_INFO_LEFT_OUT, ProbeNoteCode.VERSION_LEFT_OUT}
)
"""The notes that say why a request is not sent. [policy]"""

PROBE_REFUSAL_ORDER: Final[tuple[StrEnum, ...]] = (
    ProbeRefusalCode.NOTHING_TO_ASK,
    RefusalCode.NOT_IN_DATABASE,
    RefusalCode.ARCHIVED,
    RefusalCode.NOT_TEMPLATE_MANAGED,
    DmRefusalCode.NOT_A_FORK_BUILD,
    DmRefusalCode.TARGET_KEY_UNKNOWN,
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
    DmLiveRefusalCode.TARGET_UNKNOWN_TO_GATEWAY,
    DmLiveRefusalCode.TARGET_KEY_MISMATCH,
)
"""Every refusal of this plan, in report order. The last two only for ``!ver`` asked for by
name of one node, once connected. [policy]"""

PROBE_NOTE_ORDER: Final[tuple[StrEnum, ...]] = (
    ProbeNoteCode.NODE_INFO_LEFT_OUT,
    ProbeNoteCode.VERSION_LEFT_OUT,
    ProbeNoteCode.KEY_NOT_CHECKED,
    *(code for code in DM_NOTE_ORDER if code is not DmNoteCode.PAGE_COUNT_UNKNOWN),
)
"""Every note of this plan, in report order. [policy]"""


@dataclass(frozen=True, slots=True)
class ProbePacket:
    """One request of the probe.

    Attributes:
        kind: What it asks for.
        size: What it and its answer are charged at.
        encryption: Whose key it is encrypted with.
        wait_seconds: How long to wait for its answer at most, ``None`` outside the model.
    """

    kind: ProbeKind
    size: PacketSize
    encryption: Encryption
    wait_seconds: float | None


@dataclass(frozen=True, slots=True)
class ProbePlan:
    """The offline plan of one probe.

    Attributes:
        destination: The asked node's ``!hex`` label.
        gateway: The gateway's label.
        packets: The requests, in sending order.
        gateway_attempts: How often the gateway sends a request nobody acknowledges.
        hop_limit: The hop limit the requests go out with.
        refusals: The refusals, in :data:`PROBE_REFUSAL_ORDER`.
        notes: The notes, in :data:`PROBE_NOTE_ORDER`.
        estimate: The cost of all requests together, its timings those of the slowest one;
            ``None`` when the region or preset is outside the model, or nothing is asked.
    """

    destination: str
    gateway: str
    packets: tuple[ProbePacket, ...]
    gateway_attempts: int
    hop_limit: int
    refusals: tuple[Finding, ...]
    notes: tuple[Finding, ...]
    estimate: DmEstimate | None

    @property
    def verdict(self) -> Verdict:
        """``REFUSED`` when any refusal stands, else ``ALLOWED``."""
        return Verdict.REFUSED if self.refusals else Verdict.ALLOWED

    @property
    def why_left_out(self) -> str:
        """Why each request that is wanted and left out is, ``""`` when none is."""
        return " ".join(note.message for note in self.notes if note.code in _LEFT_OUT)


def _deadline(preset: str, links: int, size: PacketSize, cw: int) -> float:
    """Return how long an answer can take; the model's own request is smaller than some here."""
    longer = air_time_seconds(preset, size.request_bytes) - air_time_seconds(preset, REQUEST_BYTES)
    slot = slot_ms(preset, PATH_CAD_SYMBOLS)
    modelled = deadline_seconds(preset, links, slot_ms=slot, cw=cw, reply_bytes=size.reply_bytes)
    return modelled + links * max(0.0, longer)


def _ledger(
    preset: str, region: str, sizes: Sequence[PacketSize], *, cw: int, attempts: int
) -> Ledger:
    """Charge each request and each answer once, as ``command_ledger`` does for one of them."""
    factor = firmware_spurious_factor(preset, slot_ms(preset, PATH_CAD_SYMBOLS), cw)
    requests = sum(air_time_seconds(preset, size.request_bytes) for size in sizes)
    replies = sum(air_time_seconds(preset, size.reply_bytes) for size in sizes)
    largest = len(sizes) * air_time_seconds(preset, MAX_REPLY_BYTES)
    return Ledger(
        preset=preset,
        region=region,
        cw=cw,
        budget_seconds=relay_budget_seconds(region),
        spurious_factor=factor,
        gateway_seconds=requests * factor,
        gateway_unanswered_seconds=attempts * requests,
        relay_seconds=(requests + replies) * factor,
        relay_largest_replies_seconds=(requests + largest) * factor,
        destination_seconds=replies * factor,
    )


def _estimate(
    inputs: DmInputs, preset: str, kinds: Sequence[ProbeKind], attempts: int
) -> DmEstimate:
    sizes = [PACKET_SIZES[kind] for kind in kinds]
    typical, worst = (
        _ledger(preset, inputs.region, sizes, cw=cw, attempts=attempts)
        for cw in (TYPICAL_CW, WORST_CASE_CW)
    )
    return DmEstimate(
        region=inputs.region,
        preset=preset,
        slot_ms=slot_ms(preset, PATH_CAD_SYMBOLS),
        timings=tuple(
            ReplyTiming(
                links=links,
                deadline_typical=max(_deadline(preset, links, s, TYPICAL_CW) for s in sizes),
                deadline_worst_case=max(_deadline(preset, links, s, WORST_CASE_CW) for s in sizes),
            )
            for links in range(1, _links(inputs) + 1)
        ),
        ledger=typical,
        ledger_worst_case=worst,
        spent_seconds=(
            None if inputs.journal is None else spent_seconds(inputs.journal, inputs.now)
        ),
    )


def _links(inputs: DmInputs) -> int:
    return min(inputs.hop_limit + 1, MAX_LINKS)


def _version(
    inputs: DmInputs, wanted: bool | None, blocked: Sequence[Finding], *, may_drop: bool
) -> tuple[bool, tuple[Finding, ...]]:
    """Decide on ``!ver``: whether it is sent, and what to say when it is not.

    Asked for by name, what forbids it refuses the probe, unless it may be dropped. By default
    it is only sent where a build with LoRaOTA is recorded, and left out with a note when
    something forbids it.
    """
    has_lora_ota = lora_ota_support(inputs.build_env) in (LoraOta.NODE, LoraOta.HUB)
    if wanted is False or (wanted is None and not has_lora_ota):
        return False, ()
    if not blocked:
        return True, ()
    if wanted and not may_drop:
        return True, tuple(blocked)
    left_out = Finding(ProbeNoteCode.VERSION_LEFT_OUT, f"!ver is left out: {blocked[0].message}")
    return False, (left_out,)


def _judged(
    inputs: DmInputs,
    asked: DmPlan,
    version: bool | None,
    no_key: Finding | None,
    *,
    may_drop: bool,
) -> tuple[bool, list[Finding]]:
    """Say whether ``!ver`` is sent, and what of the findings about it holds for the probe."""
    found = [f for f in (*asked.refusals, *asked.notes) if f.code not in _JUDGED_HERE]
    unencrypted = () if no_key is None else (no_key,)
    blocked = [*(f for f in found if f.code in _REFUSES_ONLY_VERSION), *unencrypted]
    has_version, said = _version(inputs, version, blocked, may_drop=may_drop)
    dropped = _REFUSES_ONLY_VERSION | (frozenset() if has_version else _ONLY_FOR_VERSION)
    findings = [*(f for f in found if f.code not in dropped), *said]
    findings.extend(journal_findings(inputs.journal))
    dest = inputs.destination
    if dest.found and not dest.key_recorded:
        findings.append(_key_not_checked(dest.label))
    return has_version, findings


def plan_probe(
    inputs: DmInputs,
    kinds: Sequence[ProbeKind],
    *,
    version: bool | None = None,
    may_drop_version: bool = False,
    no_key: Finding | None = None,
    no_node_info: Finding | None = None,
) -> ProbePlan:
    """Plan a probe from plain facts, sending nothing.

    Args:
        inputs: The facts, as for the command ``!ver``.
        kinds: What to ask for besides the version.
        version: Whether to ask ``!ver`` too; ``None`` for a recorded build with LoRaOTA only.
        may_drop_version: Whether a ``!ver`` that is asked for and forbidden is left out with a
            note, as one of several nodes, instead of refusing the probe.
        no_key: Why the connected gateway cannot encrypt to the node, ``None`` when it can or
            nothing is connected.
        no_node_info: Why node info is left out though it is in ``kinds``, as a note.

    Returns:
        The plan: requests, refusals, notes and the modelled cost.

    Raises:
        ValueError: If the inputs are for another command, or nothing is asked for.
    """
    if inputs.command is not DmCommand.VER:
        raise ValueError("a probe is planned from the facts for !ver")
    asked = plan_dm(inputs)
    has_version, findings = _judged(inputs, asked, version, no_key, may_drop=may_drop_version)
    wanted = {*kinds, *((ProbeKind.VERSION,) if has_version else ())}
    if not wanted:
        raise ValueError("a probe asks for something")
    if no_node_info is not None and ProbeKind.NODE_INFO in wanted:
        wanted.remove(ProbeKind.NODE_INFO)
        findings.append(no_node_info)
    ordered = tuple(kind for kind in ProbeKind if kind in wanted)
    dest = inputs.destination
    if not ordered:
        findings.append(_nothing_to_ask(dest.label))
    estimate = _modelled(inputs, ordered, asked.gateway_attempts)
    if estimate is not None:
        ahead = any(is_ahead(charge, inputs.now) for charge in inputs.journal or ())
        findings.extend(share_findings(estimate, ahead=ahead))
    can_encrypt = dest.key_recorded and no_key is None
    return ProbePlan(
        destination=dest.label,
        gateway=asked.gateway,
        packets=tuple(_packet(inputs, kind, estimate, can_encrypt=can_encrypt) for kind in ordered),
        gateway_attempts=asked.gateway_attempts,
        hop_limit=inputs.hop_limit,
        refusals=in_order(findings, PROBE_REFUSAL_ORDER),
        notes=in_order(findings, PROBE_NOTE_ORDER),
        estimate=estimate,
    )


def _key_not_checked(label: str) -> Finding:
    return Finding(
        ProbeNoteCode.KEY_NOT_CHECKED,
        f"the database records no public key for {label}, so nothing shows that an "
        "answer is its own.",
    )


def _nothing_to_ask(label: str) -> Finding:
    return Finding(
        ProbeRefusalCode.NOTHING_TO_ASK,
        f"nothing is left to ask {label}: what you want of it is left out, see the notes.",
    )


def _modelled(inputs: DmInputs, kinds: Sequence[ProbeKind], attempts: int) -> DmEstimate | None:
    """Return the cost, ``None`` on radio settings that mesh has no model of, or of nothing."""
    preset = inputs.preset
    if (
        not kinds
        or inputs.region != MODELLED_REGION
        or preset is None
        or preset not in PRESET_RADIO
    ):
        return None
    return _estimate(inputs, preset, kinds, attempts)


def _packet(
    inputs: DmInputs, kind: ProbeKind, estimate: DmEstimate | None, *, can_encrypt: bool
) -> ProbePacket:
    to_node = kind is ProbeKind.VERSION or (kind is ProbeKind.TELEMETRY and can_encrypt)
    size = PACKET_SIZES[kind]
    return ProbePacket(
        kind=kind,
        size=size,
        encryption=Encryption.NODE_KEY if to_node else Encryption.CHANNEL,
        wait_seconds=(
            None
            if estimate is None
            else _deadline(estimate.preset, _links(inputs), size, WORST_CASE_CW)
        ),
    )

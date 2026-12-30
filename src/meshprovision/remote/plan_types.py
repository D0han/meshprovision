"""The enums and dataclasses of an offline remote diff plan.

What :func:`~meshprovision.remote.plan.plan_dry_run` takes (the facts about the destination,
the gateway and the template) and returns (the requests, refusals, notes and the modelled
cost). The facts and findings are shared with :mod:`~meshprovision.remote.dm_plan`. Pure
data: no rule lives here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

from meshprovision.remote.budget import SettleRule
from meshprovision.remote.ledger import Ledger

__all__ = [
    "AirUtilReading",
    "Destination",
    "DirectsList",
    "DmLiveRefusalCode",
    "DmNoteCode",
    "DmRefusalCode",
    "DryRunInputs",
    "DryRunPlan",
    "Estimate",
    "Finding",
    "Gateway",
    "GatewayAuthorization",
    "InstallFacts",
    "InstallNote",
    "KnownVersion",
    "LinkTiming",
    "MeshFacts",
    "NoteCode",
    "OtaReply",
    "ProbeNoteCode",
    "ProbeRefusalCode",
    "RefusalCode",
    "ReplySize",
    "Request",
    "RequestKind",
    "SeedFacts",
    "SeedNote",
    "SeedTarget",
    "Verdict",
    "VersionSource",
]


class RequestKind(StrEnum):
    """What one request asks for.

    The AdminMessage variants are ``get_device_metadata_request``, ``get_owner_request``,
    ``get_config_request``, ``get_module_config_request`` and ``get_channel_request`` with
    index 0.
    """

    METADATA = "metadata"
    OWNER = "owner"
    CONFIG = "config"
    MODULE = "module"
    CHANNEL = "channel"


class ReplySize(StrEnum):
    """Where a planned reply's size comes from."""

    MEASURED = "measured"  # a simulator run's reply
    ESTIMATED = "estimated"  # derived from a measured reply
    MAXIMUM = "maximum"  # the largest packet, for a section no run read


class Verdict(StrEnum):
    """What the offline rules say."""

    ALLOWED = "allowed"  # every rule this version can check offline passes
    REFUSED = "refused"  # at least one refusal


class GatewayAuthorization(StrEnum):
    """What the database says about the gateway's key in the destination's admin list."""

    NOT_CHECKED = "not_checked"  # no --gateway
    AUTHORIZED = "authorized"
    NOT_AUTHORIZED = "not_authorized"
    KEY_UNKNOWN = "key_unknown"  # the gateway's row has no recorded public key
    NO_RECORD = "no_record"  # the gateway or the destination has no usable row, or the
    # gateway is the destination


class RefusalCode(StrEnum):
    """Why the plan refuses the read; declaration order is report order."""

    NOT_IN_DATABASE = "not_in_database"
    ARCHIVED = "archived"
    NOT_TEMPLATE_MANAGED = "not_template_managed"
    FIRMWARE_UNKNOWN = "firmware_unknown"
    FIRMWARE_TOO_OLD = "firmware_too_old"
    REGION_NOT_MODELLED = "region_not_modelled"
    PRESET_NOT_MODELLED = "preset_not_modelled"
    OVERRIDE_DUTY_CYCLE = "override_duty_cycle"
    SECTION_NOT_IN_TEMPLATE = "section_not_in_template"
    FULL_DIFF_ON_SLOW_PRESET = "full_diff_on_slow_preset"
    SECURITY_BELOW_2_8 = "security_below_2_8"
    GATEWAY_IS_DESTINATION = "gateway_is_destination"
    GATEWAY_NOT_IN_DATABASE = "gateway_not_in_database"
    GATEWAY_KEY_UNKNOWN = "gateway_key_unknown"
    GATEWAY_NOT_AUTHORIZED = "gateway_not_authorized"
    DESTINATION_BUSY = "destination_busy"
    OVER_POLITE_SHARE = "over_polite_share"


class NoteCode(StrEnum):
    """What the plan tells the reader without refusing; declaration order is report order."""

    PATH_UNKNOWN = "path_unknown"
    GATEWAY_ASSUMED = "gateway_assumed"
    SECURITY_SKIPPED = "security_skipped"
    ADMIN_KEY_FALLBACK = "admin_key_fallback"
    TWO_FREQUENCY_SLOTS = "two_frequency_slots"
    BUSY_UNKNOWN = "busy_unknown"
    LARGEST_REPLIES_OVER_SHARE = "largest_replies_over_share"
    WORST_CASE_OVER_SHARE = "worst_case_over_share"
    NEVER_WRITTEN = "never_written"


class DmRefusalCode(StrEnum):
    """Why a plan refuses an admin command, besides the codes of :class:`RefusalCode`."""

    NOT_A_FORK_BUILD = "not_a_fork_build"
    NO_LORA_OTA = "no_lora_ota"
    TARGET_KEY_UNKNOWN = "target_key_unknown"
    TARGET_IS_NODE = "target_is_node"
    TARGET_NOT_IN_DATABASE = "target_not_in_database"
    TARGET_NO_LORA_OTA = "target_no_lora_ota"
    BUILD_MISMATCH = "build_mismatch"
    SAME_VERSION = "same_version"
    SEED_ACTIVE = "seed_active"
    NO_FRESH_OTA_REPLY = "no_fresh_ota_reply"
    NOT_READY_TO_INSTALL = "not_ready_to_install"
    INSTALL_RECENT = "install_recent"
    BUDGET_SPENT = "budget_spent"
    TOO_SOON = "too_soon"


class DmLiveRefusalCode(StrEnum):
    """Why an admin command is not sent once connected; declaration order is report order."""

    WRONG_GATEWAY = "wrong_gateway"
    GATEWAY_KEY_MISMATCH = "gateway_key_mismatch"
    TARGET_UNKNOWN_TO_GATEWAY = "target_unknown_to_gateway"
    TARGET_KEY_MISMATCH = "target_key_mismatch"
    GATEWAY_QUEUE_FULL = "gateway_queue_full"
    JOURNAL_NOT_WRITTEN = "journal_not_written"


class DmNoteCode(StrEnum):
    """What a plan of an admin command tells, besides the codes of :class:`NoteCode`."""

    ANSWER_NOT_SEEN = "answer_not_seen"
    PAGE_COUNT_UNKNOWN = "page_count_unknown"
    SEED_AIRTIME = "seed_airtime"
    IMAGE_OLDER = "image_older"
    IMAGE_SAME = "image_same"
    IMAGE_AGE_UNKNOWN = "image_age_unknown"
    TARGET_NOT_LISTED = "target_not_listed"
    TARGET_IS_GATEWAY = "target_is_gateway"
    INSTALL_REBOOTS = "install_reboots"


class ProbeRefusalCode(StrEnum):
    """Why a plan refuses a probe, besides the codes of the plan of an admin command."""

    NOTHING_TO_ASK = "nothing_to_ask"


class ProbeNoteCode(StrEnum):
    """What a plan of a probe tells, besides the codes of the plan of an admin command."""

    VERSION_LEFT_OUT = "version_left_out"
    NODE_INFO_LEFT_OUT = "node_info_left_out"
    KEY_NOT_CHECKED = "key_not_checked"


@dataclass(frozen=True, slots=True)
class Finding:
    """One refusal or note.

    Attributes:
        code: The refusal or note code.
        message: The sentence shown to the user.
    """

    code: (
        RefusalCode
        | NoteCode
        | DmRefusalCode
        | DmLiveRefusalCode
        | DmNoteCode
        | ProbeRefusalCode
        | ProbeNoteCode
    )
    message: str


@dataclass(frozen=True, slots=True)
class AirUtilReading:
    """The destination's last-known transmit air utilisation.

    Attributes:
        percent: The reading, in percent of the last hour.
        age_seconds: How long ago it was taken, 0 or more.
    """

    percent: float
    age_seconds: float


@dataclass(frozen=True, slots=True)
class Destination:
    """What the database and the health history say about the node to read.

    Attributes:
        label: The ``!hex`` display form of the node id.
        found: The database has a row for it.
        archived: The row is archived.
        template_managed: The row's management is ``template`` (enrolled).
        firmware: The recorded firmware version string, or ``""``.
        authorized_keys: The raw public keys the node's ``authorized_admin_keys`` refs
            resolve to in the Keys sheet: last-known, never read off the device.
        key_recorded: The Keys sheet has the node's own ``<hex>_pub`` key. Only the plan of
            an admin command uses it: the command is encrypted to that key.
        air_util_tx: The newest recorded transmit air utilisation, if any.
    """

    label: str
    found: bool
    archived: bool = False
    template_managed: bool = False
    firmware: str = ""
    authorized_keys: frozenset[bytes] = frozenset()
    key_recorded: bool = False
    air_util_tx: AirUtilReading | None = None


@dataclass(frozen=True, slots=True)
class Gateway:
    """What the database says about the radio that would send the requests.

    Attributes:
        label: The ``!hex`` display form of the node id.
        found: The database has a row for it.
        archived: The row is archived.
        firmware: The recorded firmware version string, or ``""``.
        public_key: The gateway row's own ``<hex>_pub`` key, if one is recorded.
    """

    label: str
    found: bool
    archived: bool = False
    firmware: str = ""
    public_key: bytes | None = None


@dataclass(frozen=True, slots=True)
class SeedTarget:
    """What the database says about the node that is to receive a firmware image.

    Attributes:
        label: The ``!hex`` display form of the node id.
        found: The database has a row for it.
        archived: The row is archived.
        firmware: The recorded firmware version string, or ``""``.
        build_env: The recorded firmware build, or ``""``.
    """

    label: str
    found: bool
    archived: bool = False
    firmware: str = ""
    build_env: str = ""


@dataclass(frozen=True, slots=True)
class SeedNote:
    """One node was asked to send the firmware image it holds to another.

    Attributes:
        node: The ``!hex`` label of the node that sends.
        target: The label of the node that receives.
        asked_at: When it was asked, in Unix seconds.
        version: The firmware version recorded for the sending node then.
        confirmed: Whether it answered that it sends the image to that node.
        finished_at: When mesh stored the answer that says the transfer is over, in Unix
            seconds, or ``None``.
        state: The state it ended in, as the sending node names it; ``""`` while it is not
            over, and in notes of an older mesh, which knew only ``verified``. ``busy``
            already before that when the node declined because of another image.
    """

    node: str
    target: str
    asked_at: float
    version: str
    confirmed: bool = False
    finished_at: float | None = None
    state: str = ""

    @property
    def received(self) -> bool:
        """Whether it is over and the receiving node verified the whole image."""
        return self.finished_at is not None and self.state in ("", "verified")


@dataclass(frozen=True, slots=True)
class DirectsList:
    """The direct neighbours a node last listed, in an answer that had them all.

    Attributes:
        stored_at: When it was stored, in Unix seconds.
        nodes: Their ``!hex`` labels.
    """

    stored_at: float
    nodes: frozenset[str]


class VersionSource(StrEnum):
    """Where a firmware version was read."""

    DATABASE = "database"
    VER = "ver"
    OTA = "ota"


@dataclass(frozen=True, slots=True)
class KnownVersion:
    """A firmware version of a node, and how mesh knows it.

    Attributes:
        version: The version, ``""`` when it is not known.
        source: Where it was read: the node's row, or its answer to ``!ver`` or ``!ota``.
        at: When that was written, in Unix seconds, ``None`` when that is not known.
        state: For an image, what the node said of it, such as ``installed``.
        is_assumed: For an image, that the node named none and it is taken to be the version
            the node runs.
        disputed_by: For what a node runs, a later answer that calls another image
            installed, which may not run; ``None`` without one.
    """

    version: str
    source: VersionSource
    at: float | None = None
    state: str = ""
    is_assumed: bool = False
    disputed_by: KnownVersion | None = None


@dataclass(frozen=True, slots=True)
class SeedFacts:
    """What the plan of ``!seed`` needs besides the facts of every command.

    Attributes:
        target: The node that is to receive the image.
        notes: The transfers not known to be over, or ``None`` when that cannot be read.
        directs: The neighbours the sending node last listed, ``None`` when that is unknown.
        holds: The image the sending node holds, ``None`` when nobody looked.
        runs: What the receiving node runs, ``None`` when nobody looked.
    """

    target: SeedTarget
    notes: tuple[SeedNote, ...] | None
    directs: DirectsList | None = None
    holds: KnownVersion | None = None
    runs: KnownVersion | None = None


@dataclass(frozen=True, slots=True)
class OtaReply:
    """A stored answer of a node that says what image it holds: to ``!ota``, or to ``!ver``.

    Attributes:
        id: Its id in the reply store.
        stored_at: When it was stored, in Unix seconds.
        parts: Its raw text, one item per message.
        state: What the node says of the image it holds, such as ``ready``; ``""`` when mesh
            cannot read it.
        version: The version of that image, or ``""``.
        done: How many parts of it the node has.
        total: How many there are.
    """

    id: str
    stored_at: float
    parts: tuple[str, ...]
    state: str
    version: str
    done: int
    total: int


@dataclass(frozen=True, slots=True)
class InstallNote:
    """One node was asked to install the image it holds.

    Attributes:
        node: The node's ``!hex`` label.
        asked_at: When it was asked, in Unix seconds.
    """

    node: str
    asked_at: float


@dataclass(frozen=True, slots=True)
class InstallFacts:
    """What the plan of ``!install`` needs besides the facts of every command.

    Attributes:
        reply: The node's newest stored answer to ``!ota``, or ``None``.
        notes: The installs asked for lately, or ``None`` when that cannot be read.
        confirmed_id: The id of the answer a person was shown and confirmed, ``""`` before.
        later: The newest answer to ``!ver`` stored after ``reply`` that names an image too, or
            ``None``.
        declined: ``not_ready`` or ``already_installed`` when the node last answered so to an
            ``!install`` after ``reply``, else ``""``.
        runs: What the node runs, ``None`` when nobody looked.
    """

    reply: OtaReply | None
    notes: tuple[InstallNote, ...] | None
    confirmed_id: str = ""
    later: OtaReply | None = None
    declined: str = ""
    runs: KnownVersion | None = None


@dataclass(frozen=True, slots=True)
class MeshFacts:
    """What every offline plan starts from.

    Attributes:
        destination: The node to ask.
        gateway: The gateway, or ``None`` when ``--gateway`` is not given.
        region: The template's region.
        preset: The template's modem preset, or ``None`` when it runs none.
        hop_limit: The template's hop limit.
        override_duty_cycle: The template sets ``lora.override_duty_cycle``.
        settings_of: Whose region, preset, hop limit and override these are, for the
            messages: the template's, or those read from the connected gateway.
    """

    destination: Destination
    gateway: Gateway | None
    region: str
    preset: str | None
    hop_limit: int
    override_duty_cycle: bool
    settings_of: str = field(default="the template", kw_only=True)


@dataclass(frozen=True, slots=True)
class DryRunInputs(MeshFacts):
    """Everything :func:`plan_dry_run` needs, as plain facts.

    Attributes:
        template_sections: The sections the template sets (see :func:`template_sections`).
        requested_sections: The ``--section`` names; empty means a full diff.
    """

    template_sections: frozenset[str]
    requested_sections: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Request:
    """One planned request and the reply it expects.

    Attributes:
        section: The section it reads (``metadata`` for the firmware version).
        kind: What kind of AdminMessage asks for it.
        reply_bytes: The reply's size on air.
        reply_size: Where :attr:`reply_bytes` comes from.
    """

    section: str
    kind: RequestKind
    reply_bytes: int
    reply_size: ReplySize


@dataclass(frozen=True, slots=True)
class LinkTiming:
    """Deadlines and run times for one link count.

    Attributes:
        links: The number of links to the node.
        deadline_typical: One request's deadline at ``TYPICAL_CW``.
        deadline_worst_case: One request's deadline at ``WORST_CASE_CW``.
        longest_run_typical: The settle maximum plus every request running to its
            deadline, at ``TYPICAL_CW``.
        longest_run_worst_case: The same at ``WORST_CASE_CW``.
    """

    links: int
    deadline_typical: float
    deadline_worst_case: float
    longest_run_typical: float
    longest_run_worst_case: float


@dataclass(frozen=True, slots=True)
class Estimate:
    """The modelled cost of the plan.

    Attributes:
        region: The region.
        preset: The modem preset.
        slot_ms: The relays' assumed slot time.
        settle: How long to listen before the first request.
        timings: One entry per link count the hop limit allows.
        ledger: The airtime at ``TYPICAL_CW``, which decides the verdict.
        ledger_worst_case: The airtime at ``WORST_CASE_CW``, shown only.
    """

    region: str
    preset: str
    slot_ms: int
    settle: SettleRule
    timings: tuple[LinkTiming, ...]
    ledger: Ledger
    ledger_worst_case: Ledger


@dataclass(frozen=True, slots=True)
class DryRunPlan:
    """The offline plan of one remote diff.

    Attributes:
        destination: The node's ``!hex`` label.
        gateway: The gateway's label, or ``None``.
        full_diff: No ``--section`` was given.
        firmware_recorded: The recorded firmware string, or ``""``.
        firmware_version: The parsed version, or ``None``.
        security_read: The ``security`` section is among the requests.
        gateway_authorization: What the database says about the gateway's key.
        gateway_attempts: The gateway's transmissions charged per unanswered request.
        air_util_tx: The destination's last-known transmit air utilisation, if any.
        requests: The requests, the metadata first.
        refusals: The refusals, in code order.
        notes: The notes, in code order.
        estimate: The modelled cost, or ``None`` when the region or preset is outside the
            model.
    """

    destination: str
    gateway: str | None
    full_diff: bool
    firmware_recorded: str
    firmware_version: tuple[int, int, int] | None
    security_read: bool
    gateway_authorization: GatewayAuthorization
    gateway_attempts: int
    air_util_tx: AirUtilReading | None
    requests: tuple[Request, ...]
    refusals: tuple[Finding, ...]
    notes: tuple[Finding, ...]
    estimate: Estimate | None

    @property
    def verdict(self) -> Verdict:
        """``REFUSED`` when any refusal stands, else ``ALLOWED``."""
        return Verdict.REFUSED if self.refusals else Verdict.ALLOWED

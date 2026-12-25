"""Transactional plan execution against a live device.

This module and :mod:`meshprovision.provisioning.device_write` (the
per-section writers it sequences) are the only places in the project that
*write* protobuf config to a device (:mod:`meshprovision.provisioning.detect`
is the only place that *reads* one). :func:`apply_plan` executes a
:class:`~meshprovision.provisioning.plan.ChangePlan` with a
write-then-read-back-verify guarantee: every section written is
re-confirmed from a fresh reconnect before the ``Nodes``/``Keys`` sheets
are ever touched, and
:func:`~meshprovision.provisioning.persist.persist_result` is the single
gate that decides whether the ODS may be updated at all -- it refuses
outright when any write is left in an uncertain state. That gate lives in
:mod:`meshprovision.provisioning.persist`; this module imports and
re-exports it via ``__all__`` unchanged.

The BLE-PIN generator
(:func:`~meshprovision.provisioning.device_write.generate_ble_pin`,
re-exported here) lives with the writers, since a PIN is
provisioning-time-generated secret material with the same
write-then-verify lifecycle as an admin key.

**Session management and outcome types** (``WriteStatus``,
``WriteResult``, ``ApplyOutcome``, the ``DeviceSession`` protocol,
``ReconnectingSession``, ``InPlaceSession``) live in
:mod:`meshprovision.provisioning.apply_session` -- this module imports
and re-exports every one of them via ``__all__`` unchanged, so a caller
may still import any of them from here.

Secret hygiene: nothing in this module ever logs, prints, or otherwise
renders raw key bytes, base64 key strings, or a BLE PIN. Every
human-facing representation of a secret field goes through
:func:`meshprovision.crypto.redact.fingerprint` first; ``WriteResult``
documents ``expected``/``actual`` as always-redacted strings.

Exception discipline: the only broad ``except`` in this module is
:data:`~meshprovision.provisioning.device_write.DEVICE_EXCEPTIONS` plus
:func:`~meshprovision.provisioning.connection.device_io_errors`, which
exists specifically because ``meshtastic.util.our_exit()`` -- called by
``Node.writeConfig`` and ``Node.setOwner`` on a bad section name or an
empty name -- raises ``SystemExit``, and letting that propagate would
kill the ``mesh`` process mid-provision. ``device_io_errors()`` adds the
library exception types a device read/write can raise besides
``OSError`` & co, including a BLE write failure
(``BLEInterface.BLEError``/``BleakError``), which otherwise escapes as a
raw traceback since it is not an ``OSError`` subclass. Every catch
converts to a :class:`~meshprovision.errors.ProvisioningError` subclass
or a ``WriteResult``; nothing here ever does a bare ``except Exception``.
"""

from __future__ import annotations

import contextlib
import dataclasses
import hmac
import logging
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, Final

from meshprovision.crypto import redact
from meshprovision.crypto.keys import KeyPair
from meshprovision.device_id import same_hardware, trusted_device_id
from meshprovision.errors import (
    ConnectionBackendError,
    DetectionError,
    EnumMappingError,
    PlanConflictError,
    ProvisioningError,
)
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.provisioning import connection, detect
from meshprovision.provisioning.apply_session import (
    DEFAULT_RECONNECT_ATTEMPTS,
    DEFAULT_SETTLE_SECONDS,
    ApplyOutcome,
    DeviceSession,
    InPlaceSession,
    ReconnectingSession,
    WriteResult,
    WriteStatus,
)
from meshprovision.provisioning.device_write import (
    DEVICE_EXCEPTIONS,
    apply_field,
    generate_ble_pin,
    write_default_channel,
    write_section,
)
from meshprovision.provisioning.persist import persist_result
from meshprovision.provisioning.plan import ChangePlan, SectionChange
from meshprovision.provisioning.plan_admin_keys import KeyPlan
from meshprovision.provisioning.readback import verify_plan

if TYPE_CHECKING:
    from meshtastic.mesh_interface import MeshInterface

__all__ = [
    "DEFAULT_RECONNECT_ATTEMPTS",
    "DEFAULT_SETTLE_SECONDS",
    "FAILED_COMMIT_HINT",
    "ApplyOutcome",
    "DeviceSession",
    "InPlaceSession",
    "ReconnectingSession",
    "WriteResult",
    "WriteStatus",
    "apply_field",
    "apply_plan",
    "generate_ble_pin",
    "persist_result",
    "write_default_channel",
    "write_section",
]

_logger = logging.getLogger(__name__)

FAILED_COMMIT_HINT: Final[str] = (
    "power-cycle the device (this discards any unsaved settings), then run "
    "`mesh provision` again: an uncommitted write may sit only in the device's memory, "
    "where a re-run would read it as current and plan nothing"
)
"""What to do after a failed commit (``AdminModule`` defers every save until it)."""


_VERIFY_READBACK_EXCEPTIONS: Final[tuple[type[BaseException], ...]] = (
    DetectionError,
    *DEVICE_EXCEPTIONS,
)
""":data:`~meshprovision.provisioning.device_write.DEVICE_EXCEPTIONS` plus
:class:`DetectionError`, for the one read-back site (:func:`apply_plan`'s
post-write verify) that can also fail to *parse* what a successful
reconnect read. Kept as its own homogeneous, unbounded tuple so it
star-unpacks cleanly alongside
:func:`~meshprovision.provisioning.connection.device_io_errors` -- mypy
does not accept a tuple literal that mixes a bare exception name with a
starred unpack of a runtime-computed tuple.
"""


def _confirmed_name(results: Sequence[WriteResult], field: str) -> str | None:
    """Find the truncated name a CONFIRMED ``owner`` write actually landed as.

    ``persist_result`` must record what firmware confirmed is really on
    the device, not what the plan wanted -- a name write that firmware
    silently truncated is reported CONFIRMED (see
    :func:`~meshprovision.provisioning.readback._verify_name`)
    since the write genuinely succeeded, but the plan's own *desired*
    value is longer than what the device actually holds. Persisting the
    desired value instead of the confirmed one would make the next run
    re-diff against a name the device doesn't have, re-plan the same
    rewrite, get truncated again, and never converge.

    Args:
        results: The verified write results from
            :func:`~meshprovision.provisioning.readback.verify_plan`.
        field: ``"short_name"`` or ``"long_name"``.

    Returns:
        The truncated name actually confirmed on the device, or ``None``
        when this field's write was an exact match (or wasn't part of the
        plan at all) -- callers fall back to the plan's desired value in
        that case.
    """
    for result in results:
        if result.section == "owner" and result.field == field and result.actual is not None:
            return result.actual
    return None


def _run_name_phase(iface: MeshInterface, plan: ChangePlan) -> WriteResult | None:
    """Execute the name (owner) phase of a plan.

    Always passes ``is_licensed=plan.name_change.desired_is_licensed``
    (which always equals the device's current live value -- see
    :class:`~meshprovision.provisioning.plan_types.NameChange`) so this
    write never resets it to ``Node.setOwner``'s own ``False`` default.
    ``is_unmessagable`` is passed through unconditionally too;
    ``Node.setOwner`` only touches the device's value when it is not
    ``None``, so this is a no-op whenever neither the template nor the
    live device has ever set one.

    The short name is sent only when it changes: ``Node.setOwner`` strips
    a name it is given and exits on a blank one, so an unchanged short
    name could otherwise be rewritten (``"AB "`` becomes ``"AB"``, never
    verified) or, when the device reports none, fail the whole write.
    The long name is always sent, since ``setOwner`` sets ``is_licensed``
    only alongside it; an unchanged padded long name is stripped, which
    matches the stripped value the database records.

    Args:
        iface: The connected interface to write through.
        plan: The plan whose ``name_change`` should be applied.

    Returns:
        A :class:`WriteResult` describing a failure, or ``None`` when the
        name phase was empty or succeeded (verification happens later,
        in :func:`~meshprovision.provisioning.readback.verify_plan`).
    """
    name_change = plan.name_change
    if name_change.is_empty:
        return None

    try:
        # Node.setOwner print()s its own short-name truncation notice (and
        # our_exit its errors) to stdout, which would corrupt --json output.
        with contextlib.redirect_stdout(sys.stderr):
            iface.localNode.setOwner(
                long_name=name_change.desired_long_name,
                # None leaves set_owner.short_name empty, and AdminModule::
                # handleSetOwner (checked on firmware master, not a release
                # tag) copies a name only when it is non-empty (meshtastic's
                # own --set-owner relies on this), so the device keeps its
                # short name. is_licensed, by contrast, is applied
                # unconditionally: hence long_name is always sent.
                short_name=name_change.desired_short_name if name_change.short_changed else None,
                is_licensed=name_change.desired_is_licensed,
                is_unmessagable=name_change.desired_is_unmessagable,
            )
    except SystemExit:
        # Node.setOwner's our_exit on a blank name: SystemExit(1) says only "1".
        return WriteResult(
            "owner",
            WriteStatus.FAILED,
            "Failed to set owner: the device library refused an empty or whitespace-only name",
        )
    except (*DEVICE_EXCEPTIONS, *connection.device_io_errors()) as exc:
        return WriteResult("owner", WriteStatus.FAILED, f"Failed to set owner: {exc}")
    return None


def _backend_error_detail(exc: ConnectionBackendError) -> str:
    """Render a single-line detail string for a failed reconnect, including any hint.

    ``str(exc)`` alone drops the hint (see ``MeshprovisionError.__str__``),
    and ``user_message`` isn't right here either -- it inserts a newline
    before the hint, which would break the CLI's one-line
    ``label: FAILED -- message`` rendering.

    Args:
        exc: The reconnect failure to describe.

    Returns:
        ``f"{exc} (hint: {exc.hint})"`` when a hint is set, else ``str(exc)``.
    """
    if exc.hint:
        return f"{exc} (hint: {exc.hint})"
    return str(exc)


def _identity_mismatch(plan: ChangePlan, got: NodeId) -> WriteResult:
    """Build the ``FAILED`` result for a reconnect that answered as a different node.

    Scope note: this is an accidental-swap detector, not an
    authentication control. A node number is not a credential --
    :mod:`meshprovision.provisioning.plan`'s admin-key-identity checks
    (``node_key_admin_refs``) are what refuse a *deliberate* impostor
    that reports the expected node number. This check only catches the
    device physically answering the reconnect being a different one than
    the plan was built for (a bench "unplug, plug next" mixup, or a
    serial path re-enumerating onto a different device).

    Args:
        plan: The plan being applied.
        got: The node id the reconnected device actually reported.

    Returns:
        A ``"<verify>"`` :class:`WriteResult` with
        :attr:`WriteStatus.FAILED`.
    """
    return WriteResult(
        "<verify>",
        WriteStatus.FAILED,
        f"reconnected to a different node ({got.display}) than this plan was built for "
        f"({plan.node_id.display}); stopped",
    )


def _skip_unwritten(sections: Iterable[str], reason: str) -> list[WriteResult]:
    """Record each of ``sections`` as never sent to the device.

    Only for sections no write was ever attempted for -- a section that
    may have reached the device is never reported "not written" (see
    :func:`_unconfirmed_after_failed_commit`).

    Args:
        sections: Section names (``"owner"`` for the name phase).
        reason: Why they were not written, completing ``"not written: ..."``.

    Returns:
        One :attr:`WriteStatus.SKIPPED` result per section, in order.
    """
    return [WriteResult(s, WriteStatus.SKIPPED, f"not written: {reason}") for s in sections]


def _unconfirmed_after_failed_commit(
    plan: ChangePlan, results: Sequence[WriteResult], attempted: Sequence[str]
) -> list[WriteResult]:
    """Report everything sent before a failed commit as uncertain, never as unwritten.

    The commit may have landed even though it raised (the bytes may have
    left the host). Nothing is re-read either: an open transaction holds
    its writes in memory only, so a reconnect could read back values a
    reboot then discards. Firmware 2.8 also saves an abandoned
    transaction by itself, without a reboot, when the first admin
    message arrives 60 s or more after its last write
    (``AdminModule::expireStaleEditTransaction``, 2.8.0 to 2.8.3 and
    ``develop``; 2.7.26 has none): whether the writes persist or are
    lost then depends on what reaches the node first, that or a reboot.

    Args:
        plan: The plan being applied.
        results: The results recorded so far; a section that already has
            one (its own write failed) is not reported twice.
        attempted: The sections whose write was sent, in order.

    Returns:
        One :attr:`WriteStatus.UNCONFIRMED` result per sent section with
        no result yet, the owner phase first.
    """
    recorded = {r.section for r in results}
    sent = ([] if plan.name_change.is_empty else ["owner"]) + list(attempted)
    return [
        WriteResult(
            section,
            WriteStatus.UNCONFIRMED,
            "sent outside the settings transaction; not verified because the commit failed"
            if section == "default_channel"
            else "sent inside the settings transaction, but the commit failed; "
            "the device may or may not have saved it (firmware 2.8 saves it on the "
            "first admin message 60 s or more later, unless it reboots first)",
        )
        for section in sent
        if section not in recorded
    ]


def _stopped(
    plan: ChangePlan, results: Sequence[WriteResult], *, security_attempted: bool
) -> ApplyOutcome:
    """Build the outcome of a real (non-dry-run) apply that carries no database record.

    Every early return of :func:`apply_plan` and its final not-fully-confirmed
    outcome share this shape; only a fully confirmed run adds a record.

    Args:
        plan: The plan being applied.
        results: Every result recorded so far.
        security_attempted: Whether the ``security`` write was sent.

    Returns:
        The :class:`ApplyOutcome`, with no record.
    """
    return ApplyOutcome(
        node_id=plan.node_id,
        results=tuple(results),
        dry_run=False,
        security_attempted=security_attempted,
    )


def _write_in_order(
    iface: MeshInterface,
    changes: Iterable[SectionChange],
    *,
    key_plan: KeyPlan,
    keypair: KeyPair | None,
    firmware_version: str,
    stop_reason: str | None,
) -> tuple[list[WriteResult], list[str], str | None]:
    """Write ``changes`` in order, stopping at the first failure.

    SECTION_ORDER's invariant ("security is always last") is enforced
    here: once anything upstream has failed, nothing further is written
    -- security included, since it is not the only section that can
    restrict later management (e.g. serial_enabled). A re-run always
    re-plans fresh from the device, so stopping loses no correctness,
    only progress on a run that is already uncertain.

    Args:
        iface: The connected interface to write through.
        changes: The sections to write, in order.
        key_plan: The plan's key plan, passed to :func:`write_section`.
        keypair: The freshly generated keypair, if any.
        firmware_version: The device's firmware version, passed to
            :func:`write_section`.
        stop_reason: Why writing had already stopped before the first of
            ``changes`` (every one is then skipped), or ``None``.

    Returns:
        ``(results, attempted, stop_reason)``: a result for every section
        that failed or was skipped (none for one written successfully);
        the sections whose write was sent -- successfully, or failing
        after the bytes may have left the host -- in order; and the stop
        reason after the last section.
    """
    results: list[WriteResult] = []
    attempted: list[str] = []
    for change in changes:
        if stop_reason is not None:
            results.extend(_skip_unwritten([change.section], f"stopped because {stop_reason}"))
            continue

        try:
            if change.section == "default_channel":
                write_default_channel(iface, change)
            else:
                write_section(
                    iface,
                    change,
                    key_plan=key_plan,
                    keypair=keypair,
                    firmware_version=firmware_version,
                )
        except (PlanConflictError, EnumMappingError) as exc:
            # Pre-I/O failure: apply_field rejected the plan before any
            # device write was attempted, so this section was never even
            # sent. PlanConflictError is a ProvisioningError subclass, so
            # this arm must come first.
            results.append(WriteResult(change.section, WriteStatus.FAILED, f"not written: {exc}"))
            stop_reason = f"{change.section} could not be written"
            continue
        except ProvisioningError as exc:
            # The write call itself failed -- the bytes may have left the
            # host, so this section IS counted as attempted.
            attempted.append(change.section)
            results.append(
                WriteResult(
                    change.section,
                    WriteStatus.FAILED,
                    f"{exc} (the device may or may not have applied it)",
                )
            )
            stop_reason = f"the {change.section} write failed"
            continue

        attempted.append(change.section)
    return results, attempted, stop_reason


def _holds_our_new_key(
    plan: ChangePlan, live_after: detect.LiveConfig, *, keypair: KeyPair | None
) -> bool:
    """Tell whether the reconnected device holds the keypair this run generated.

    That private key exists nowhere else: a device holding it is the one
    this run wrote to.

    Args:
        plan: The plan being applied.
        live_after: The freshly re-read live configuration.
        keypair: The keypair this run applied, if any.

    Returns:
        ``True`` only when the plan regenerated the key and the device
        reports exactly its private half (compared in constant time).
    """
    return (
        plan.key_plan.regenerate
        and keypair is not None
        and live_after.security.private_key is not None
        and hmac.compare_digest(live_after.security.private_key.reveal(), keypair.private.reveal())
    )


def _proven_renumber(
    plan: ChangePlan, live_after: detect.LiveConfig, *, keypair: KeyPair | None
) -> bool:
    """Tell whether a reconnect to another id is the firmware 2.8 renumber this run caused.

    Firmware >= 2.8 sets the node id to the CRC-32 of the public key when
    the key changes (verified in firmware source, ``createNewIdentity``),
    so after this run's key write and reboot the same device answers as
    ``key_derived_id(keypair.public)``. Accepted only with both proofs: the
    device holds this run's private key, and reports exactly that id.
    Firmware-agnostic: an older device never reports that id.

    Args:
        plan: The plan being applied.
        live_after: The freshly re-read live configuration.
        keypair: The keypair this run applied, if any.

    Returns:
        ``True`` when the new id is proven to be the same device's.
    """
    return (
        keypair is not None
        and _holds_our_new_key(plan, live_after, keypair=keypair)
        and live_after.node_id == key_derived_id(keypair.public)
    )


def _possible_node_renumber(
    plan: ChangePlan, live_after: detect.LiveConfig, *, keypair: KeyPair | None
) -> WriteResult | None:
    """Give a renumber to an unexpected id, by the device holding our key, its own diagnostic.

    The device the reconnect answered from holds the private key this
    process just generated, a secret that exists nowhere else -- strong
    evidence it is the same device -- but it reports an id other than the
    one firmware 2.8 derives from that key (:func:`_proven_renumber` has
    already ruled that case in). Not a swap, not the expected renumber
    either: stopped, nothing persisted.

    Args:
        plan: The plan being applied.
        live_after: The freshly re-read live configuration from the
            device that answered the reconnect.
        keypair: The freshly generated keypair, when the plan regenerated
            one.

    Returns:
        The distinct ``"<verify>"`` :class:`WriteResult` when the device
        holds our key; otherwise ``None`` (the caller falls back to
        :func:`_identity_mismatch`'s ordinary message).
    """
    if keypair is None or not _holds_our_new_key(plan, live_after, keypair=keypair):
        return None
    return WriteResult(
        "<verify>",
        WriteStatus.FAILED,
        f"the device now reports node {live_after.node_id.display} but holds the keypair "
        "this run generated. Its node number appears to have changed, but not to "
        f"{key_derived_id(keypair.public).display}, the id firmware 2.8+ derives from that "
        "key; stopped; the database was NOT updated",
    )


def _verify_after_apply(
    plan: ChangePlan,
    session: DeviceSession,
    prior_results: Sequence[WriteResult],
    *,
    attempted: Sequence[str],
    keypair: KeyPair | None,
    settle_seconds: float,
    sleep: Callable[[float], None],
    on_reconnect: Callable[[], None] | None,
) -> ApplyOutcome:
    """Reconnect, re-read the device, and verify every write :func:`apply_plan` sent.

    The final phase of :func:`apply_plan`: every write has already been
    sent or skipped, and nothing further is ever written. Only a fully
    confirmed run returns an outcome with a database record.

    Args:
        plan: The plan being applied.
        session: The device session to re-read through.
        prior_results: Every result recorded by the write phases.
        attempted: The sections whose write was sent, in order; also
            what ``security_attempted`` is derived from.
        keypair: The freshly generated (or adopted) keypair, if any.
        settle_seconds: Pause before the verification reconnect.
        sleep: Sleep function, injectable for tests.
        on_reconnect: Called right before ``session.refresh()``.

    Returns:
        The final :class:`ApplyOutcome`.
    """
    results = list(prior_results)
    security_attempted = "security" in attempted

    sleep(settle_seconds)
    if on_reconnect is not None:
        on_reconnect()
    try:
        fresh_iface = session.refresh()
    except ConnectionBackendError as exc:
        results.append(
            WriteResult(
                "<verify>",
                WriteStatus.FAILED,
                f"Could not reconnect to verify the writes: {_backend_error_detail(exc)}",
            )
        )
        return _stopped(plan, results, security_attempted=security_attempted)

    try:
        live_after = detect.read_live_config(fresh_iface)
        device_pub = fresh_iface.getPublicKey()
    except (*_VERIFY_READBACK_EXCEPTIONS, *connection.device_io_errors()) as exc:
        results.append(
            WriteResult(
                "<verify>",
                WriteStatus.FAILED,
                f"Reconnected, but could not read back the device state to verify: {exc}",
            )
        )
        return _stopped(plan, results, security_attempted=security_attempted)

    if (
        same_hardware(
            trusted_device_id(plan.device_id, plan.hw_model),
            trusted_device_id(live_after.device_id, live_after.hw_model),
        )
        is False
    ):
        # Same session, same firmware: a different hardware id is a different device
        # (a native node's id is configured or a host MAC: never compared).
        results.append(
            WriteResult(
                "<verify>",
                WriteStatus.FAILED,
                f"reconnected to other hardware (device_id {live_after.device_id}, not "
                f"{plan.device_id}); stopped; the database was NOT updated",
            )
        )
        return _stopped(plan, results, security_attempted=security_attempted)

    renumbered = live_after.node_id != plan.node_id and _proven_renumber(
        plan, live_after, keypair=keypair
    )
    if live_after.node_id != plan.node_id and not renumbered:
        # Never run verify_plan against another device: its comparisons
        # would be meaningless, and a CONFIRMED line would be actively
        # misleading. 3b: when this run generated a keypair that the
        # reconnected device -- despite the different node number --
        # actually holds, give it a distinct message, but the refusal to
        # persist is identical either way.
        results.append(
            _possible_node_renumber(plan, live_after, keypair=keypair)
            or _identity_mismatch(plan, live_after.node_id)
        )
        return _stopped(plan, results, security_attempted=security_attempted)

    results.extend(
        verify_plan(
            plan,
            live_after,
            keypair=keypair,
            device_public_key=device_pub,
            attempted_sections=frozenset(attempted),
            read_back=session.reads_back,
        )
    )

    outcome = _stopped(plan, results, security_attempted=security_attempted)
    if renumbered:
        # The same device, proven by the key: the outcome follows it.
        outcome = dataclasses.replace(
            outcome, node_id=live_after.node_id, previous_node_id=plan.node_id
        )
    if outcome.uncertain or not outcome.ok:
        _logger.warning(
            "Node %s left in an UNCERTAIN STATE: %s",
            plan.node_id.display,
            ", ".join(
                f"{r.section}.{r.field}" if r.field else r.section for r in outcome.failures()
            ),
        )
        return outcome

    fingerprint = redact.fingerprint(keypair.public) if keypair is not None else None
    record = plan.to_record(
        confirmed_short_name=_confirmed_name(outcome.results, "short_name"),
        confirmed_long_name=_confirmed_name(outcome.results, "long_name"),
    )
    if renumbered:
        record = record.with_updates(node_id=live_after.node_id.hex)
    return dataclasses.replace(outcome, public_key_fingerprint=fingerprint, record=record)


def _commit_after_interrupt(iface: MeshInterface) -> None:
    """Send the settings commit once more after an interrupt cut it short, and say so.

    One attempt only, and a further interrupt ends it: the library waits for
    space in its send queue without a timeout, so holding signals back here
    could hang on a stuck device. The caller re-raises the interrupt, so the
    database is never updated for this run. When the first commit did reach
    the device, it gets two.

    Args:
        iface: The interface the transaction was opened on.
    """
    try:
        _logger.warning(
            "Interrupted before the settings transaction was committed; "
            "sending the commit once more"
        )
        iface.localNode.commitSettingsTransaction()
    except KeyboardInterrupt:
        _logger.error(
            "Interrupted again: the settings may not be committed; %s", FAILED_COMMIT_HINT
        )
    except (*DEVICE_EXCEPTIONS, *connection.device_io_errors()) as exc:
        _logger.error("Could not commit the settings transaction: %s; %s", exc, FAILED_COMMIT_HINT)
    else:
        _logger.warning(
            "The settings commit was sent; once the device has rebooted, run `mesh provision` "
            "again to check it and write what is left"
        )


def apply_plan(
    plan: ChangePlan,
    session: DeviceSession,
    *,
    keypair: KeyPair | None = None,
    dry_run: bool = False,
    settle_seconds: float = DEFAULT_SETTLE_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    on_reconnect: Callable[[], None] | None = None,
) -> ApplyOutcome:
    """Execute a change plan against a live device with a write-then-verify guarantee.

    Never raises for a verification mismatch: the caller inspects
    :attr:`ApplyOutcome.exit_code`, :attr:`ApplyOutcome.may_update_database`,
    or :meth:`ApplyOutcome.failures`. It does propagate a lost reconnect
    as an uncertain outcome (never as an exception) -- a device that
    cannot be re-read is by definition unverified, and the ODS must not
    be written.

    Writes the owner (name) phase and every non-``security``,
    non-``default_channel`` section inside one settings transaction
    (``beginSettingsTransaction()`` / ``commitSettingsTransaction()``),
    opened only when there is something to write in it -- a plan whose
    only sections are ``security``/``default_channel`` writes them
    directly, with no transaction at all. This mirrors the upstream
    meshtastic CLI: an untransacted ``writeConfig`` implicitly saves and,
    for most sections, reboots the device (firmware 2.8 applies a ``lora``
    write and unchanged ``device``/``display``/``power`` reboot fields
    live), so wrapping these writes in one transaction means only the
    commit reboots the device, once.
    The transaction is committed exactly once, unconditionally, even when
    a section failed partway through (:attr:`SectionChange.reboots_device`
    plays no role in this any more -- it remains a plan-rendering/display
    field only). ``default_channel`` is never part of this transaction at
    all, regardless of session kind: :func:`write_default_channel` sends
    ``AdminMessage.set_channel`` via ``Node.writeChannel()``, structurally
    unrelated to ``begin``/``commitSettingsTransaction()`` (which only
    ever affect ``writeConfig``). When :attr:`DeviceSession.reads_back` is
    ``True`` (the normal, reconnecting session), ``default_channel`` and
    ``security`` are both deferred past the commit, written in that order
    on a freshly reconnected interface -- this reuses the *existing*
    post-commit reconnect+identity-check that otherwise exists solely to
    gate the deferred ``security`` write; no new reconnect is invented for
    ``default_channel``. This is the conservative choice given
    ``writeChannel`` applying without a reboot is read in the firmware
    source only (``handleSetChannel``), never tried on a device: if it does
    trigger an unexpected reboot, every config/module
    field has already safely landed (the transaction already committed),
    and the reboot is caught by the same reconnect+identity-check machinery
    ``security`` already relies on. When ``reads_back`` is ``False``
    (``InPlaceSession``/``--no-reconnect``), both ``default_channel`` and
    ``security`` are written in their natural :data:`~meshprovision.
    provisioning.plan.SECTION_ORDER` position within the single untransacted
    loop instead (``default_channel`` still never touches the transaction
    itself, it just runs in the same pass): a non-reconnecting session
    cannot safely commit and then send further writes to a device that may
    still be rebooting from that commit, since ``InPlaceSession.refresh()``
    cannot wait out a real reboot or obtain a fresh handle.

    Stops on the first failure: once the name phase or any section fails
    to write, every remaining section (``default_channel``/``security``
    included) is recorded :attr:`WriteStatus.SKIPPED` and never sent to
    the device -- a ``default_channel`` failure cascades into ``security``
    being skipped the same way any other section's failure does. This is
    what enforces :data:`~meshprovision.provisioning.plan.SECTION_ORDER`'s
    documented invariant -- without it, a later section (not only
    ``security``) could still land after an earlier one failed, including
    one that locks the node against further management. The final verify
    pass only checks sections that were actually attempted (see
    :func:`~meshprovision.provisioning.readback.verify_plan`'s
    ``attempted_sections``).

    Every way this function returns early still accounts for each part of
    the plan that never reached the device: those sections (and the owner
    phase) are recorded SKIPPED with a "not written: ..." message, so the
    caller can list exactly what was not written. A failed
    ``beginSettingsTransaction()`` skips the owner phase and every section.
    A stop after the commit (a failed mid-plan reconnect or identity check)
    skips whatever was deferred past it -- ``default_channel`` as well as
    ``security``. Sections already committed by then carry no result of
    their own; the ``"<verify>"`` failure stands for them. A failed
    ``commitSettingsTransaction()`` is the exception: everything already
    sent is recorded :attr:`WriteStatus.UNCONFIRMED` (the commit may or may
    not have landed), anything deferred is SKIPPED, and nothing is re-read
    -- an open transaction holds its writes in memory only, so a read-back
    could confirm values a reboot then loses.

    An interrupt (Ctrl-C, or SIGTERM/SIGHUP raised as one) still commits the
    open transaction before it propagates. One that lands before that commit
    is sent -- during it, or a second one while it is being sent -- gets one
    more commit attempt, and the log says whether that went out; see
    :func:`_commit_after_interrupt`.

    Every reconnect (the one mid-plan refresh right after committing the
    transaction, when ``default_channel``/``security`` remain to be
    written on a reconnecting session, and the final verify) also confirms
    the device that answered is still the same node the plan was built
    for, via :func:`~meshprovision.provisioning.detect.read_node_id`. That
    mid-plan refresh -- and the identity check that follows it -- is gated
    purely on whether a ``security`` section is present and the session
    reads back (see ``defer_security`` below); ``default_channel`` rides
    along on that same gate rather than having one of its own. So it is
    skipped entirely when the plan has no ``security`` section at all
    (even if it has a ``default_channel`` one -- that case writes
    ``default_channel`` untransacted, in its natural
    :data:`~meshprovision.provisioning.plan.SECTION_ORDER` position,
    with no deferral and no extra reconnect), on a non-reconnecting
    session, or when an earlier failure already means both
    ``default_channel`` and ``security`` will be skipped. A mismatch is an
    unconditional, unbypassable hard stop: nothing further is written, no
    result claims a confirmed write, and
    :attr:`ApplyOutcome.may_update_database` is ``False``. There is no
    legitimate workflow where the connected node's id changes mid-run --
    ``ReconnectingSession`` exists only to re-read the same device -- and
    this scope is deliberately narrow: it catches an *accidental* swap
    (a bench mixup, a serial path re-enumerating), not a deliberate
    impostor that reports the expected node number, which is
    :mod:`~meshprovision.provisioning.plan`'s admin-key-identity gate's
    territory, not this one's.

    Args:
        plan: The change plan to execute.
        session: The device session to write and re-read through.
        keypair: The freshly generated keypair, required when
            ``plan.key_plan.regenerate`` is set. The caller may also pass
            the device's own already-existing keypair when
            ``plan.key_plan.adopt_device_key`` is set instead -- this
            function never writes or verifies it (nothing changed on the
            device to verify against), but the same value flows through
            to :func:`persist_result`, which does record it.
        dry_run: When ``True``, no device writes are attempted; every
            result is :attr:`WriteStatus.SKIPPED`.
        settle_seconds: Pause before the one mid-plan reconnect (after
            committing the settings transaction, before ``security``),
            and again before the final verification reconnect.
        sleep: Sleep function, injectable for tests.
        on_reconnect: Called right before each ``session.refresh()`` --
            covers the quiet several-second window during which a reboot
            reconnect happens, so a caller with a CLI context can warn an
            operator not to unplug or swap the device while it waits.
            ``apply.py`` has no CLI context of its own, so this stays a
            plain callback.

    Returns:
        The full :class:`ApplyOutcome`.

    Raises:
        PlanConflictError: If ``plan.key_plan.regenerate`` is set but
            ``keypair`` is ``None``. Raised before any write is attempted.
    """
    if plan.key_plan.regenerate and keypair is None:
        raise PlanConflictError(
            "Plan requires a fresh keypair but none was supplied", field="security.private_key"
        )

    if plan.is_empty:
        # Nothing to write or verify -- but a real (non-dry-run) apply of an
        # empty plan still counts as a successful, certain outcome, so the
        # caller's persist_result can refresh the ODS's last_updated_ts.
        return ApplyOutcome(
            node_id=plan.node_id,
            results=(),
            dry_run=dry_run,
            record=None if dry_run else plan.to_record(),
        )

    if dry_run:
        skipped: list[WriteResult] = []
        if not plan.name_change.is_empty:
            skipped.append(WriteResult("owner", WriteStatus.SKIPPED, "dry run"))
        for change in plan.sections:
            skipped.append(WriteResult(change.section, WriteStatus.SKIPPED, "dry run"))
        return ApplyOutcome(node_id=plan.node_id, results=tuple(skipped), dry_run=True)

    results: list[WriteResult] = []
    attempted: list[str] = []
    stop_reason: str | None = None
    iface = session.interface

    security_section = plan.section("security")
    channel_section = plan.section("default_channel")
    non_security_sections = tuple(
        s for s in plan.sections if s.section not in ("security", "default_channel")
    )
    needs_transaction = (not plan.name_change.is_empty) or any(
        not s.is_empty for s in non_security_sections
    )

    # Only a reconnecting session defers `security` to its own write,
    # after the transaction commits -- see this function's docstring for
    # why a non-reconnecting session (InPlaceSession/--no-reconnect) must
    # keep it inside the one transaction instead. Short-circuits before
    # ever touching `session.reads_back` when there's no transaction (a
    # security-only plan) or no `security` section at all.
    defer_security = needs_transaction and security_section is not None and session.reads_back
    sections_to_write = non_security_sections if defer_security else plan.sections
    # What a reconnecting session holds back until after the commit, in write order.
    deferred_changes = (
        tuple(s for s in (channel_section, security_section) if s is not None)
        if defer_security
        else ()
    )
    deferred = tuple(s.section for s in deferred_changes)

    commit_exc: BaseException | None = None
    body_finished = False
    # True once no transaction can be left open: the commit was sent, or it (or
    # the begin) failed with a device error, which is reported on its own.
    commit_settled = not needs_transaction
    try:
        if needs_transaction:
            try:
                iface.localNode.beginSettingsTransaction()
            except (*DEVICE_EXCEPTIONS, *connection.device_io_errors()) as exc:
                commit_settled = True
                results.append(
                    WriteResult(
                        "<verify>",
                        WriteStatus.FAILED,
                        f"Could not begin a settings transaction: {exc}",
                    )
                )
                results.extend(
                    _skip_unwritten(
                        [
                            *([] if plan.name_change.is_empty else ["owner"]),
                            *(s.section for s in plan.sections),
                        ],
                        "could not begin a settings transaction",
                    )
                )
                return _stopped(plan, results, security_attempted=False)

        try:
            name_failure = _run_name_phase(iface, plan)
            if name_failure is not None:
                results.append(name_failure)
                stop_reason = "the owner (name) write failed"

            section_results, sent, stop_reason = _write_in_order(
                iface,
                sections_to_write,
                key_plan=plan.key_plan,
                keypair=keypair,
                firmware_version=plan.firmware_version,
                stop_reason=stop_reason,
            )
            results.extend(section_results)
            attempted.extend(sent)
            body_finished = True
        finally:
            # Unconditional once opened, even when a section above failed
            # partway through: an untransacted write saves (and mostly reboots) after
            # every section, so a transaction left open would otherwise leave
            # whatever already reached the device un-persisted.
            if needs_transaction:
                try:
                    iface.localNode.commitSettingsTransaction()
                except (*DEVICE_EXCEPTIONS, *connection.device_io_errors()) as exc:
                    commit_exc = exc
                    if not body_finished:
                        # Another exception is already propagating and wins;
                        # without this the commit failure would vanish.
                        _logger.error(
                            "Could not commit the settings transaction: %s; %s",
                            exc,
                            FAILED_COMMIT_HINT,
                        )
                commit_settled = True
    except KeyboardInterrupt:
        # Ctrl-C, SIGTERM or SIGHUP before the commit went out: during it, or a
        # second one while the `finally` above was still sending it.
        if not commit_settled:
            _commit_after_interrupt(iface)
        raise

    if commit_exc is not None:
        results.append(
            WriteResult(
                "<verify>",
                WriteStatus.FAILED,
                f"Could not commit the settings transaction: {commit_exc}; {FAILED_COMMIT_HINT}",
            )
        )
        results.extend(_unconfirmed_after_failed_commit(plan, results, attempted))
        results.extend(
            _skip_unwritten(
                deferred, "stopped because the settings transaction could not be committed"
            )
        )
        # In-place, security was written inside the transaction.
        return _stopped(plan, results, security_attempted="security" in attempted)

    if defer_security:
        if stop_reason is not None:
            results.extend(_skip_unwritten(deferred, f"stopped because {stop_reason}"))
        else:
            # The commit above is what actually reboots the device (not any
            # individual section write any more) -- this is the one mid-plan
            # reconnect, covering that reboot before `security` is sent.
            sleep(settle_seconds)
            if on_reconnect is not None:
                on_reconnect()
            try:
                iface = session.refresh()
            except ConnectionBackendError as exc:
                results.append(
                    WriteResult(
                        "<verify>",
                        WriteStatus.FAILED,
                        "Could not reconnect after committing settings to continue the "
                        f"plan: {_backend_error_detail(exc)}; stopped",
                    )
                )
                results.extend(
                    _skip_unwritten(
                        deferred,
                        "stopped because the device could not be reconnected after "
                        "committing settings",
                    )
                )
                return _stopped(plan, results, security_attempted=False)

            # Confirm the device that answered this reconnect is still the
            # one this plan was built for, before `security` -- the freshly
            # generated keypair and admin keys -- is ever sent. Unconditional:
            # no override flag, per this project's rule for identity-sensitive
            # operations (see this function's docstring).
            try:
                got = detect.read_node_id(iface)
            except (*_VERIFY_READBACK_EXCEPTIONS, *connection.device_io_errors()) as exc:
                results.append(
                    WriteResult(
                        "<verify>",
                        WriteStatus.FAILED,
                        "reconnected, but could not confirm the node's identity before "
                        f"continuing: {exc}; stopped",
                    )
                )
                results.extend(
                    _skip_unwritten(
                        deferred,
                        "stopped because the node's identity could not be confirmed after "
                        "reconnecting",
                    )
                )
                return _stopped(plan, results, security_attempted=False)
            if got != plan.node_id:
                results.append(_identity_mismatch(plan, got))
                results.extend(
                    _skip_unwritten(deferred, "stopped after reconnecting to a different node")
                )
                return _stopped(plan, results, security_attempted=False)

            # default_channel also shares this reconnect rather than getting
            # its own: it lands here, immediately before security, so a
            # channel-write failure cascades into security being SKIPPED via
            # the same stop_reason mechanism every other section already uses.
            deferred_results, sent, _ = _write_in_order(
                iface,
                deferred_changes,
                key_plan=plan.key_plan,
                keypair=keypair,
                firmware_version=plan.firmware_version,
                stop_reason=None,
            )
            results.extend(deferred_results)
            attempted.extend(sent)

    return _verify_after_apply(
        plan,
        session,
        results,
        attempted=attempted,
        keypair=keypair,
        settle_seconds=settle_seconds,
        sleep=sleep,
        on_reconnect=on_reconnect,
    )

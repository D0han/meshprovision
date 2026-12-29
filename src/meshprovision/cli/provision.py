"""``mesh provision`` and the reusable provisioning pipeline.

This module owns two things: the ``provision`` click command itself, and
the CLI-shaped pipeline (transport resolution, device session management,
plan build/render, confirm, apply, persist) that
:mod:`meshprovision.cli.admin`'s ``mesh admin bootstrap`` reuses wholesale
rather than duplicating. The pipeline's pure half -- admin-key resolution,
the weak-key audits, name allocation -- lives in
:mod:`meshprovision.provisioning.pipeline`, below the CLI layer, because
none of it needs a :class:`~meshprovision.cli.common.CliContext`.

``mesh provision`` is also the drift-repair path: for an already-provisioned
node :func:`run_provision` reports drift via
:func:`meshprovision.provisioning.repair.diff_record`, then builds a single
:class:`~meshprovision.provisioning.plan.PlanInputs` and applies it the same
way it does for a fresh node. ``build_plan`` already implements the
already-provisioned defaults: with ``desired_short_name``/``desired_long_name``
left ``None`` (see :func:`meshprovision.provisioning.node_fleet.choose_names`)
the database's names win, and the
recorded BLE PIN is reused because this module passes it back in. From
:mod:`meshprovision.provisioning.repair` this module uses ``diff_record``
and ``Drift``.

Secret hygiene: nothing here ever prints/logs a BLE PIN, a base64 key, or
raw key bytes. Identification always goes through
:func:`meshprovision.crypto.redact.fingerprint` or the already-redaction-safe
``ChangePlan.describe()``/``to_json_dict()`` and ``ApplyOutcome.describe()``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final, NamedTuple, TypeVar

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    handle_cli_errors,
    pass_cli,
)
from meshprovision.cli.db_discard import discard_extra_content_option
from meshprovision.cli.fleet_views import defined_fleets
from meshprovision.cli.help_format import MeshCommand
from meshprovision.cli.mesh_keycheck import (
    NO_FETCH_HELP,
    MeshPreflight,
    preflight_key_data,
    provision_mesh_decision,
)
from meshprovision.cli.next_steps import command_again, print_next, reach_options
from meshprovision.cli.peers_sync import sync_peers_after_provision
from meshprovision.cli.plan_output import (
    render_plan,
    summarize_notifications,
    warn_notifications,
)
from meshprovision.cli.provision_apply import ProvisionOptions, apply_and_persist
from meshprovision.cli.provision_fleet import (
    fleet_and_name_options,
    load_node_templates,
    pick_fleet,
    warn_not_recorded,
    warn_taken_names,
)
from meshprovision.cli.provision_keys import (
    finalize_admin_key_rotation_error,
    refuse_other_node_ref,
    renumbering_bootstrap_note,
    select_keypair,
    taken_node_ids,
    template_for_bootstrap,
)
from meshprovision.cli.transport import (
    TransportOptions,
    device_session,
    resolve_backend,
    transport_options,
)
from meshprovision.db import pending_keys, schema
from meshprovision.db.schema import KeyType, ManagementMode
from meshprovision.errors import (
    AdminKeyRotationRefusedError,
    ExitCode,
    NodeArchivedError,
    NodeNotEnrolledError,
    PlanConflictError,
    SettingsError,
)
from meshprovision.firmware import derives_node_id_from_key
from meshprovision.hints import after_dry_run, after_provision
from meshprovision.network.maintenance import maintenance_note
from meshprovision.network.store import NETWORK_DIRNAME
from meshprovision.nodeid import NodeId
from meshprovision.provisioning import apply, connection, detect, repair
from meshprovision.provisioning import plan as plan_mod
from meshprovision.provisioning.fromradio_capture import collect_notifications
from meshprovision.provisioning.node_fleet import choose_names
from meshprovision.provisioning.pipeline import (
    alias_would_rotate_admin_key,
    audit_live_admin_keys,
    audit_node_key,
    duplicate_candidate_keys,
    is_host_generated_key,
    match_admin_key_refs,
    node_key_admin_refs,
    resolve_admin_keys,
    resolve_removed_admin_refs,
)
from meshprovision.provisioning.plan_security import switches_serial_api_off
from meshprovision.provisioning.renumbered import (
    left_behind_pending,
    refuse_key_held_elsewhere,
    refuse_renumbered,
    region_first_refusal,
    same_name_rows,
)

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.config.template import TemplateConfig
    from meshprovision.db.keys import KeyRepository
    from meshprovision.db.pending_keys import PendingKeypair
    from meshprovision.provisioning.device_notices import DeviceNotification
    from meshprovision.provisioning.fromradio_capture import NotificationLog
    from meshprovision.provisioning.node_fleet import NodeTemplates

__all__ = [
    "ProvisionOptions",
    "ProvisionResult",
    "provision",
    "provisioning_options",
    "render_plan",
    "run_provision",
]

F = TypeVar("F", bound=Callable[..., Any])


_PROVISIONING_OPTIONS: Final = (
    click.option(
        "--dry-run",
        is_flag=True,
        default=False,
        help=(
            "Print the plan; write nothing to the database or the device (key data more "
            "than a week old is still fetched unless --no-fetch)."
        ),
    ),
    click.option(
        "-y", "--yes", is_flag=True, default=False, help="Assume yes to every confirmation."
    ),
    click.option(
        "--enroll",
        is_flag=True,
        default=False,
        help="Bring an observed (mesh adopt-recorded) node under template management.",
    ),
    click.option(
        "--allow-lockdown",
        is_flag=True,
        default=False,
        help="Explicitly authorize enabling security.is_managed when the safety gates pass.",
    ),
    click.option(
        "--allow-weak-admin-key",
        is_flag=True,
        default=False,
        help=(
            "Authorize admin keys that fail the weak-key audit. "
            "Does not relax the security.is_managed safety gate."
        ),
    ),
    click.option(
        "--force-regenerate-key",
        is_flag=True,
        default=False,
        help="Regenerate the node keypair unconditionally.",
    ),
    click.option(
        "--no-reconnect",
        is_flag=True,
        default=False,
        help="Verify writes against the in-memory interface only (weaker guarantee).",
    ),
    discard_extra_content_option,
    click.option("--no-fetch", is_flag=True, default=False, help=NO_FETCH_HELP),
    click.option(
        "--json",
        "json_output",
        is_flag=True,
        default=False,
        help="Emit JSON instead of human text.",
    ),
)


def provisioning_options(func: F) -> F:
    """Apply the ten shared provisioning-behavior options to a command.

    Declared once and shared by ``mesh provision`` and ``mesh admin
    bootstrap``; the option names correspond 1:1 to
    :class:`ProvisionOptions`'s fields (excluding ``admin_ref``, which
    only ``admin bootstrap`` sets, via its own ``--ref`` option, and
    ``--discard-extra-content``, which goes to
    :meth:`~meshprovision.cli.common.CliContext.open_database`).

    Args:
        func: The command function to decorate.

    Returns:
        ``func`` with every provisioning option attached, in help order.
    """
    for option in reversed(_PROVISIONING_OPTIONS):
        func = option(func)
    return func


@dataclass(frozen=True, slots=True)
class ProvisionResult:
    """The full outcome of one :func:`run_provision` call.

    Attributes:
        node_id: The provisioned node's id; after a proven firmware 2.8
            renumber, the id it reports now.
        plan: The change plan that was built and (unless a dry run)
            applied.
        persisted: Whether the database was updated.
        exit_code: The process exit code this run should produce.
        template: The template the plan was built from: the node's
            fleet's, else the one given.
        notifications: The client notifications the device sent during
            the run, in arrival order.
    """

    node_id: NodeId
    plan: plan_mod.ChangePlan
    persisted: bool
    exit_code: int
    template: TemplateConfig
    notifications: tuple[DeviceNotification, ...] = ()


class _GatheredPlanInputs(NamedTuple):
    """What :func:`run_provision` needs from :func:`_gather_plan_inputs`.

    ``live``, the recorded public key and whether a pending keypair was
    recovered travel inside :attr:`inputs` (its ``live``,
    ``db_public_key`` and ``pending_keypair_recovered`` fields).
    ``pending_owner`` is the id the pending keypair's file is named after,
    cleared after the save: the node's own id, or the id it had when
    firmware 2.8 renumbered it after the key write. ``bootstrap_note`` is
    :func:`~meshprovision.cli.provision_keys.template_for_bootstrap`'s
    note, printed only once every refusal before the plan has passed.
    ``mesh_key_json`` is the pre-flight mesh key check's ``--json`` form.
    """

    inputs: plan_mod.PlanInputs
    detection: detect.Detection
    drifts: tuple[repair.Drift, ...]
    pending_path: Path
    pending_owner: NodeId | None
    bootstrap_note: str | None
    mesh_key_json: Mapping[str, object] | None = None


def _load_pending(
    ctx: CliContext,
    db: DbSession,
    live: detect.LiveConfig,
    *,
    has_row: bool,
    renumbered: PendingKeypair | None,
) -> PendingKeypair | None:
    """Load the node's pending keypair, or one it holds that is filed under its old id.

    Args:
        ctx: The shared CLI context.
        db: The already-open database session.
        live: The device's live configuration.
        has_row: Whether the node's id has a row of its own: then a keypair
            filed under another id is taken only when that id has no row
            at all (``mesh db renumber`` moved the row but could not move
            the file), and is never a reason to refuse.
        renumbered: For a node without a row, what
            :func:`~meshprovision.provisioning.renumbered.refuse_renumbered`
            already found, so the pending files are searched once.

    Returns:
        The pending keypair filed under the node's id; else one it holds
        (both halves) filed under another id whose derived id it now
        reports (firmware 2.8 renumbered it after the key write) when that
        id has no row (see
        :func:`~meshprovision.provisioning.renumbered.renumbered_pending`
        and :func:`~meshprovision.provisioning.renumbered.left_behind_pending`);
        else ``None``.
    """
    pending = pending_keys.load_pending(db.path, live.node_id)
    public, private = live.security.real_public_key, live.security.real_private_key
    if pending is not None or public is None or private is None:
        return pending
    if has_row:
        held = pending_keys.find_pending_holding(db.path, public=public, private=private)
        found = left_behind_pending(live, held, nodes=db.nodes)
    else:
        found = renumbered
    if found is not None:
        ctx.info(
            f"The device holds the pending keypair of {found.node_id.display} and reports the id "
            f"derived from it (firmware >= 2.8): recovering it for {live.node_id.display}."
        )
    return found


def _mesh_admin_refs(
    admin_refs: tuple[str, ...],
    live: detect.LiveConfig,
    keys: KeyRepository,
    *,
    admin_ref: str | None,
) -> tuple[str, ...]:
    """Name the admin refs the device's key backs, for the mesh key check only.

    The rotation gate's refs leave out the ``--ref`` alias of ``mesh admin
    bootstrap`` when its material is the device's own key (a first
    bootstrap under an imported key, or a re-run). Mesh evidence must never
    regenerate such a key either: the alias guard would then refuse the
    run, on the word of anyone replaying the public key. Only that alias is
    added: a spare ref in no ``admin_nodes`` or an ``observed-*`` row is no
    functioning admin key and never stops the regeneration.

    Args:
        admin_refs: The admin refs the rotation gate uses.
        live: The device's live configuration.
        keys: The ``Keys`` sheet repository.
        admin_ref: The ``--ref`` of ``mesh admin bootstrap``, ``None`` otherwise.

    Returns:
        ``admin_refs``, plus the alias's ref when it registers the device's
        key, sorted.
    """
    public_key = live.security.real_public_key
    if public_key is None or admin_ref is None or admin_ref == live.node_id.hex:
        return admin_refs
    alias = schema.ref_for(admin_ref, KeyType.ADMIN_PUBLIC)
    record = keys.find(alias)
    if record is None or record.material() != public_key:
        return admin_refs
    return tuple(sorted({*admin_refs, alias}))


def _gather_plan_inputs(
    ctx: CliContext,
    session: apply.DeviceSession,
    db: DbSession,
    template: TemplateConfig,
    opts: ProvisionOptions,
    fleets: NodeTemplates,
    mesh: MeshPreflight | None = None,
) -> _GatheredPlanInputs:
    """Read the device and the database, and assemble the plan's inputs.

    The first half of :func:`run_provision`: detection, the archived and
    not-enrolled refusals, drift, admin-key resolution and audits, the
    pending-keypair recovery check, name and BLE-PIN allocation, and the
    admin-key identity refs. Nothing is written anywhere.

    Args:
        ctx: The shared CLI context.
        session: The already-open device session.
        db: The already-open database session.
        template: The validated provisioning template.
        opts: The operator's provisioning flags.
        mesh: The pre-flight mesh key data (see
            :mod:`meshprovision.cli.mesh_keycheck`), ``None`` when skipped.
        fleets: Every fleet's version of ``template``.

    Returns:
        The plan inputs, the detection, any drift, and the path of this
        node's pending-keypair file (the recovered one when there is one).

    Raises:
        AdminKeyCapacityError: If the resolved admin-key set exceeds the
            firmware's capacity.
        LockdownRefusedError: If a bootstrap's ``--ref`` is a still
            unregistered ``admin_nodes`` entry, no entry is left to
            authorize and the template sets ``is_managed`` (see
            :func:`~meshprovision.cli.provision_keys.template_for_bootstrap`).
        NamespaceExhaustedError: If a name pattern's namespace is
            exhausted while allocating a new name.
        NodeArchivedError: If the node's database record was archived
            via ``mesh db forget``.
        NodeNotEnrolledError: If the node's database record has
            ``management == ManagementMode.OBSERVED`` and ``opts.enroll``
            is not set.
        NodeRenumberedError: If the node has no row under its id but is a
            database node firmware >= 2.8 renumbered, or holds the key of
            an archived row or of a row renumbered to that key's derived
            id (see :mod:`meshprovision.provisioning.renumbered`).
        PlanConflictError: If a bootstrap's ``--ref`` is a node id other than
            the device's (see
            :func:`~meshprovision.cli.provision_keys.refuse_other_node_ref`),
            the node is in a ``manage: false`` fleet, or its fleet's nodes
            are named by hand and it has no name.
        TemplateValidationError: If the row names a fleet that no fleets
            file defines.
    """
    iface = session.interface
    live = detect.read_live_config(iface)
    refuse_other_node_ref(opts.admin_ref, live.node_id)

    record = db.nodes.find(live.node_id)
    renumbered: PendingKeypair | None = None
    if record is None:
        renumbered = refuse_renumbered(live, nodes=db.nodes, keys=db.keys, db_path=db.path)
        refuse_key_held_elsewhere(live, nodes=db.nodes, keys=db.keys)
    detection = detect.classify(live, db_entry=record)
    ctx.info(detection.summary())

    if record is not None and record.is_archived:
        raise NodeArchivedError(
            f"Node {live.node_id.display} was archived via `mesh db forget`.",
            node_id=live.node_id.display,
        )

    # Before the enrollment check, whose hint would be wrong for a fleet
    # that --enroll does not open.
    choice = pick_fleet(ctx, fleets, record, requested=opts.fleet)

    if record is not None and record.management is ManagementMode.OBSERVED and not opts.enroll:
        raise NodeNotEnrolledError(
            f"Node {live.node_id.display} was recorded by `mesh adopt` and is not yet "
            "under template management.",
            node_id=live.node_id.display,
        )

    known_bad = ctx.known_bad_keys()

    rejected = audit_live_admin_keys(live, known_bad=known_bad)

    drifts: tuple[repair.Drift, ...]
    removed_admin_key_refs: tuple[str, ...]
    if record is not None:
        pubmap = db.keys.public_key_map()
        drifts = repair.diff_record(live, record, public_keys=pubmap)
        removed_admin_key_refs = resolve_removed_admin_refs(record, pubmap, rejected)
    else:
        drifts = ()
        removed_admin_key_refs = ()

    plan_template, bootstrap_note = template_for_bootstrap(choice.template, db.keys, opts.admin_ref)
    admin_keys = resolve_admin_keys(db.keys, plan_template, known_bad=known_bad)

    db_public_key: bytes | None = None
    db_key_record = db.keys.find(schema.ref_for(live.node_id.hex, KeyType.ADMIN_PUBLIC))
    if db_key_record is not None:
        db_public_key = db_key_record.material()

    # Recovery check for a write-ahead pending keypair (batch #35, see
    # meshprovision.db.pending_keys): a prior interrupted regenerate may
    # have left a keypair on disk that the device still holds. Both halves
    # must match exactly -- the private half is what proves this is the
    # device the pending keypair was actually written to.
    pending = _load_pending(ctx, db, live, has_row=record is not None, renumbered=renumbered)
    pending_matches = (
        pending is not None
        and live.security.public_key is not None
        and live.security.private_key is not None
        and pending.matches(public=live.security.public_key, private=live.security.private_key)
    )
    if pending is not None and not pending_matches:
        # %Y-%m-%dT%H:%M:%SZ, not .isoformat(): the latter's microseconds
        # field is a bare 6-digit run indistinguishable from a BLE PIN by
        # this project's own stderr secret-hygiene check.
        pending_ts = pending.created_ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        # Not "kept": a regenerate later in this run overwrites the file
        # (write_pending), and a successful persist removes it
        # (clear_pending) -- it survives only a run that does neither.
        ctx.warn(
            f"A pending keypair from {pending_ts} for this node does not "
            f"match the device; it was not used. It stays at {pending.path} only until "
            f"this run writes a new pending keypair or updates the database."
        )

    host_generated = is_host_generated_key(db.keys, live) or pending_matches
    node_key_compromised, node_key_reason = audit_node_key(
        live,
        known_bad=known_bad,
        known_public_keys=duplicate_candidate_keys(db.keys, live.node_id),
        host_generated=host_generated,
    )

    warn_taken_names(ctx, db.nodes, live.node_id, opts)
    desired_short, desired_long = choose_names(
        db.nodes,
        choice,
        existing=record,
        rename=opts.rename,
        short_name=opts.short_name,
        long_name=opts.long_name,
    )

    ble_pin = (
        record.ble_pin.get_secret_value()
        if (record is not None and record.ble_pin is not None)
        else apply.generate_ble_pin()
    )

    # The template itself, never a fleet's version of it: no fleet decides
    # which keys are admin keys.
    admin_refs = node_key_admin_refs(live.node_id, keys=db.keys, nodes=db.nodes, template=template)

    # Secondary check (S1 1b): the live-reported key claims material registered
    # under some OTHER ref -- not this node's own recorded identity or an alias
    # of it -- meaning the device claims to hold someone else's admin key.
    # Folded into the same node_key_admin_refs tuple: the gate in
    # plan_node_keypair already only fires when the plan changes the key, so
    # this never produces a false refusal when nothing would change.
    if live.security.public_key is not None:
        public_key_map = db.keys.public_key_map()
        own_material_refs = (
            match_admin_key_refs(db_public_key, public_key_map) if db_public_key is not None else ()
        )
        # First capture under a named --ref: the operator explicitly named this
        # alias, its recorded material is what matched (that's why it's about to
        # be "adopted"), and node_key_compromised (run earlier in
        # plan_node_keypair) already proved the device holds the matching
        # private key. Recording it as <hex>_pub rotates nothing, so this one
        # ref is exempted from the identity-conflict set. Any OTHER matching ref
        # -- including a clone of a different node's key -- still refuses.
        exempt_refs = (
            frozenset({schema.ref_for(opts.admin_ref, KeyType.ADMIN_PUBLIC)})
            if db_public_key is None and opts.admin_ref is not None
            else frozenset()
        )
        identity_conflict_refs = tuple(
            ref
            for ref in match_admin_key_refs(live.security.public_key, public_key_map)
            if ref not in own_material_refs and ref not in exempt_refs
        )
        admin_refs = tuple(sorted({*admin_refs, *identity_conflict_refs}))

    mesh_key = provision_mesh_decision(
        ctx,
        mesh,
        live,
        compromised=node_key_compromised,
        reason=node_key_reason,
        admin_refs=_mesh_admin_refs(admin_refs, live, db.keys, admin_ref=opts.admin_ref),
    )
    inputs = plan_mod.PlanInputs(
        live=live,
        template=plan_template,
        db_entry=record,
        state=detection.state,
        admin_keys=admin_keys,
        rejected_admin_keys=rejected,
        removed_admin_key_refs=removed_admin_key_refs,
        desired_short_name=desired_short,
        desired_long_name=desired_long,
        ble_pin=ble_pin,
        node_key_compromised=mesh_key.compromised,
        node_key_reason=mesh_key.reason,
        db_public_key=db_public_key,
        force_regenerate_key=opts.force_regenerate_key,
        allow_lockdown=opts.allow_lockdown,
        allow_weak_admin_key=opts.allow_weak_admin_key,
        node_key_admin_refs=admin_refs,
        pending_keypair_recovered=pending_matches,
        same_name_rows=(
            same_name_rows(live, nodes=db.nodes)
            if detection.state is detect.NodeState.FOREIGN
            else ()
        ),
        mesh_key_notes=mesh_key.plan_notes,
        fleet=choice.name,
    )
    # The recovered file's own path, which may carry an older spelling of
    # the database's name (see pending_keys.load_pending).
    pending_path = pending_keys.pending_key_path(db.path, live.node_id)
    if pending is not None:
        pending_path = pending.path
    return _GatheredPlanInputs(
        inputs=inputs,
        detection=detection,
        drifts=drifts,
        pending_path=pending_path,
        pending_owner=pending.node_id if pending is not None else None,
        bootstrap_note=bootstrap_note,
        mesh_key_json=mesh_key.json,
    )


def _serial_api_refusal(
    change_plan: plan_mod.ChangePlan, transport: connection.Transport
) -> PlanConflictError | None:
    """Refuse a plan that switches off the serial API the run is connected over.

    The firmware stops serving its API over serial as soon as
    ``security.serial_enabled`` is false (see
    :func:`~meshprovision.provisioning.plan_security.switches_serial_api_off`):
    the verify reconnect, and every later ``mesh`` run over USB, would get
    no answer. There is no override flag; BLE or TCP can make the change.

    Args:
        change_plan: The plan about to be applied.
        transport: The transport this run is connected over.

    Returns:
        The refusal when the plan switches the serial API off over a
        serial connection; else ``None``.
    """
    security = change_plan.section("security")
    if (
        transport is not connection.Transport.SERIAL
        or security is None
        or not switches_serial_api_off(security)
    ):
        return None
    return PlanConflictError(
        "security.serial_enabled false switches off the serial API this run is connected "
        "over: the verify could not reconnect, and the node would stop answering over USB.",
        field="security.serial_enabled",
        hint=(
            "Run `mesh provision` over BLE (--ble-address) or TCP (--host) to make this change, "
            "or keep serial_enabled true in the template."
        ),
    )


def _maintenance_note(ctx: CliContext, node: NodeId, *, renumbers: bool) -> str | None:
    """Read the maintenance note from the stored network data, if the cache can be trusted.

    The note is information only, so a cache directory others can write
    skips it with a warning instead of refusing the run.
    """
    try:
        directory = ctx.trusted_cache_dir(create=False) / NETWORK_DIRNAME
    except SettingsError as exc:
        ctx.warn(f"Maintenance note skipped: {exc.message}")
        return None
    return maintenance_note(node, directory, renumbers=renumbers)


def run_provision(
    ctx: CliContext,
    session: apply.DeviceSession,
    db: DbSession,
    template: TemplateConfig,
    opts: ProvisionOptions,
    *,
    transport: connection.Transport,
    fleets: NodeTemplates,
    notifications: NotificationLog | None = None,
    mesh: MeshPreflight | None = None,
) -> ProvisionResult:
    """Run the full provisioning pipeline against an already-open device session.

    Detects the node's state, checks for a recoverable write-ahead
    pending keypair from an earlier interrupted run (see
    :mod:`meshprovision.db.pending_keys`), diffs any existing database
    record for drift, resolves and audits admin keys, builds the change
    plan, prints it, and -- unless ``opts.dry_run`` is set -- confirms,
    writes the pending keypair ahead of any device write when regenerating,
    applies the plan to the device, optionally registers an admin alias,
    and persists the result to the database.

    Args:
        ctx: The shared CLI context.
        session: The already-open device session.
        db: The already-open database session.
        template: The validated provisioning template.
        opts: The operator's provisioning flags.
        transport: The transport ``session`` is connected over, for the
            serial-API refusal.
        notifications: The log collecting the device's client
            notifications (see
            :func:`~meshprovision.provisioning.fromradio_capture.collect_notifications`):
            those received before the plan go with it, the later ones
            are printed after the verify. ``None`` reports none.
        mesh: The pre-flight mesh key data, loaded before the database
            lock (see :func:`~meshprovision.cli.mesh_keycheck.preflight_key_data`).
        fleets: Every fleet's version of ``template`` (see
            :func:`~meshprovision.cli.provision_fleet.load_node_templates`),
            from which the node's is picked.

    Returns:
        The full :class:`ProvisionResult`.

    Raises:
        AdminKeyCapacityError: If the resolved admin-key set exceeds the
            firmware's capacity.
        AtomicWriteError: If a fresh keypair's write-ahead pending file
            could not be written. Raised before any device write.
        LockdownRefusedError: If the template requests
            ``security.is_managed=true`` but the safety gates are not
            satisfied.
        NamespaceExhaustedError: If a name pattern's namespace is
            exhausted while allocating a new name.
        NodeArchivedError: If the node's database record was archived
            via ``mesh db forget``.
        NodeNotEnrolledError: If the node's database record has
            ``management == ManagementMode.OBSERVED`` and ``opts.enroll``
            is not set.
        NodeRenumberedError: If the node is a database node firmware
            >= 2.8 renumbered; its row must be moved first.
        PlanConflictError: If the plan would set a firmware >= 2.8
            device's LoRa region for the first time (see
            :func:`~meshprovision.provisioning.renumbered.region_first_refusal`),
            regenerate a key with ``--no-reconnect``, or switch off the
            serial API over a serial ``transport``; or if the node's fleet
            is not managed, or needs a name that was not given. Raised
            before anything is written, ``--dry-run`` included.
        TemplateValidationError: If the node's row names a fleet that no
            fleets file defines.
        click.Abort: If the operator declines the confirmation prompt.
    """
    gathered = _gather_plan_inputs(ctx, session, db, template, opts, fleets, mesh)
    inputs, detection, drifts, pending_path, pending_owner, bootstrap_note, _ = gathered
    live = inputs.live
    db_public_key = inputs.db_public_key
    pending_matches = inputs.pending_keypair_recovered
    try:
        change_plan = plan_mod.build_plan(inputs)
    except AdminKeyRotationRefusedError as exc:
        raise finalize_admin_key_rotation_error(
            exc, live, pending_path=pending_path, public_keys=db.keys.public_key_map()
        ) from exc

    if opts.no_reconnect and change_plan.key_plan.regenerate:
        raise PlanConflictError(
            "--no-reconnect cannot verify a key regeneration: it never reconnects, so it "
            "can only compare against the in-memory interface, which cannot tell a key that "
            "genuinely persisted apart from one firmware silently discarded on reboot "
            "(firmware #7449). A FACTORY node always regenerates a key, so it can never be "
            "provisioned with --no-reconnect.",
            field="security.public_key",
            hint="Re-run without --no-reconnect.",
        )

    region_refusal = region_first_refusal(change_plan, live)
    if region_refusal is not None:
        raise region_refusal

    serial_refusal = _serial_api_refusal(change_plan, transport)
    if serial_refusal is not None:
        raise serial_refusal

    if opts.admin_ref is not None and opts.admin_ref != change_plan.node_id.hex:
        existing_alias_pub = db.keys.find(schema.ref_for(opts.admin_ref, KeyType.ADMIN_PUBLIC))
        if existing_alias_pub is not None and alias_would_rotate_admin_key(
            existing_alias_public_key=existing_alias_pub.material(),
            plan_regenerates=change_plan.key_plan.regenerate,
            plan_adopts_device_key=change_plan.key_plan.adopt_device_key,
            live_public_key=live.security.public_key,
            db_public_key=db_public_key,
        ):
            raise finalize_admin_key_rotation_error(
                AdminKeyRotationRefusedError(
                    f"{opts.admin_ref!r} already names a different admin key; refusing to "
                    "re-point it.",
                    reason="alias",
                    admin_refs=(schema.ref_for(opts.admin_ref, KeyType.ADMIN_PUBLIC),),
                ),
                live,
                pending_path=pending_path,
            )

    if bootstrap_note is not None:
        if (
            opts.admin_ref == live.node_id.hex
            and change_plan.key_plan.regenerate
            and derives_node_id_from_key(live.firmware_version)
        ):
            bootstrap_note = renumbering_bootstrap_note(bootstrap_note, opts.admin_ref)
        ctx.info(bootstrap_note)
    seen = notifications.notifications if notifications is not None else ()
    seen_dropped = notifications.dropped if notifications is not None else 0
    render_plan(
        ctx,
        change_plan,
        drifts=drifts,
        json_output=opts.json_output,
        notifications=seen,
        dropped_notifications=seen_dropped,
        discarded=db.discarded,
        mesh_key_check=gathered.mesh_key_json,
    )

    if opts.dry_run:
        return ProvisionResult(
            node_id=change_plan.node_id,
            plan=change_plan,
            persisted=False,
            exit_code=int(ExitCode.OK),
            template=inputs.template,
            notifications=seen,
        )

    if not change_plan.is_empty:
        if detection.state is detect.NodeState.FOREIGN:
            ctx.warn(
                "This node is not in the database and does not look factory-default; "
                "it may belong to someone else."
            )
        note = (
            _maintenance_note(
                ctx,
                change_plan.node_id,
                renumbers=change_plan.key_plan.regenerate
                and derives_node_id_from_key(live.firmware_version),
            )
            if change_plan.reboots_device
            else None
        )
        if note is not None:
            ctx.warn(note)
        question = f"Apply this plan to {change_plan.node_id.display} over {session.describe()}?"
        if not ctx.confirm(question, default=False):
            raise click.Abort()

    keypair = select_keypair(
        change_plan,
        live,
        taken=taken_node_ids(db.nodes, db.keys, own=change_plan.node_id),
    )

    if keypair is not None and change_plan.key_plan.regenerate:
        # Write-ahead, before any device write (the database's write lock
        # is already held): if the run never reaches persist_result --
        # UNCERTAIN outcome, Ctrl-C, or a kill -- this is the only record
        # of the key the device is about to receive. Deliberately outside
        # apply_and_persist's own control flow, so a write-ahead failure
        # here propagates before apply.apply_plan ever runs.
        pending_keys.write_pending(db.path, change_plan.node_id, keypair, now=datetime.now(tz=UTC))

    persisted = False
    try:
        outcome, persisted = apply_and_persist(
            ctx,
            db,
            session,
            change_plan=change_plan,
            keypair=keypair,
            live=live,
            opts=opts,
            admin_nodes=template.admin_nodes,
            pending_keypair_recovered=pending_matches,
        )
    finally:
        if not persisted:
            warn_not_recorded(ctx, opts)
    if persisted and pending_owner not in (None, change_plan.node_id):
        # Named after the id the node had, when firmware 2.8 renumbered it
        # (apply_and_persist already cleared the one under the node's id).
        pending_keys.clear_pending(db.path, pending_owner)

    received = notifications.notifications if notifications is not None else ()
    dropped = notifications.dropped if notifications is not None else 0
    warn_notifications(ctx, received[len(seen) :], dropped=dropped - seen_dropped)
    if not opts.json_output:
        summarize_notifications(ctx, received, dropped=dropped)
    return ProvisionResult(
        node_id=outcome.node_id,
        plan=change_plan,
        persisted=persisted,
        exit_code=outcome.exit_code,
        template=inputs.template,
        notifications=received,
    )


@click.command(name="provision", cls=MeshCommand, context_settings=CONTEXT_SETTINGS)
@transport_options
@provisioning_options
@fleet_and_name_options
@click.option(
    "--rename", is_flag=True, default=False, help="Allow renaming an already-provisioned node."
)
@pass_cli
@handle_cli_errors
def provision(
    ctx: CliContext,
    *,
    port: str | None,
    ble_address: str | None,
    ble_scan: bool,
    host: str | None,
    interface: str | None,
    timeout: int,
    ble_scan_timeout: float,
    dry_run: bool,
    yes: bool,
    enroll: bool,
    allow_lockdown: bool,
    allow_weak_admin_key: bool,
    force_regenerate_key: bool,
    rename: bool,
    fleet: str | None,
    short_name: str | None,
    long_name: str | None,
    no_reconnect: bool,
    discard_extra_content: bool,
    no_fetch: bool,
    json_output: bool,
) -> None:
    """Provision a connected Meshtastic device from the configured template.

    Connects over serial, BLE, or TCP; detects whether the device is
    factory-default, already provisioned, or foreign; builds and prints
    an exact change plan; and, unless ``--dry-run`` is passed, applies it
    to the device and records the result in the ODS database.

    With a fleets.yaml beside the template, the node gets the settings of
    the fleet its row or ``--fleet`` names; a node of a fleet with manage:
    false is refused.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        port: Explicit serial port, from ``--port``.
        ble_address: Explicit BLE address, from ``--ble-address``.
        ble_scan: Whether to force BLE and scan, from ``--ble-scan``.
        host: Explicit TCP host, from ``--host``.
        interface: Forced transport name, from ``--interface``.
        timeout: Connect timeout, in seconds, from ``--timeout``.
        ble_scan_timeout: BLE scan duration, from ``--ble-scan-timeout``.
        dry_run: Whether to skip all writes, from ``--dry-run``.
        yes: Whether to assume yes to confirmations, from ``-y``/``--yes``.
        enroll: Whether to bring an observed node under template
            management, from --enroll.
        allow_lockdown: Whether to authorize ``security.is_managed``, from
            ``--allow-lockdown``.
        allow_weak_admin_key: Whether to authorize admin keys that fail
            the weak-key audit, from ``--allow-weak-admin-key``.
        force_regenerate_key: Whether to force key regeneration, from
            ``--force-regenerate-key``.
        rename: Whether renaming is allowed, from ``--rename``.
        fleet: The fleet to provision the node as, from ``--fleet``.
        short_name: The node's new short name, from ``--short-name``.
        long_name: The node's new long name, from ``--long-name``.
        no_reconnect: Whether to skip the reconnect-verify step, from
            ``--no-reconnect``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        no_fetch: Whether the mesh key check uses stored data only, from
            ``--no-fetch``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        SystemExit: With the run's exit code, when it is non-zero.
    """
    ctx = ctx.with_assume_yes(yes)
    transport_opts = TransportOptions(
        interface=connection.Transport(interface) if interface is not None else None,
        port=port,
        ble_address=ble_address,
        ble_scan=ble_scan,
        host=host,
        timeout=timeout,
        ble_scan_timeout=ble_scan_timeout,
    )
    opts = ProvisionOptions(
        dry_run=dry_run,
        enroll=enroll,
        allow_lockdown=allow_lockdown,
        allow_weak_admin_key=allow_weak_admin_key,
        force_regenerate_key=force_regenerate_key,
        rename=rename,
        no_reconnect=no_reconnect,
        json_output=json_output,
        no_fetch=no_fetch,
        fleet=fleet,
        short_name=short_name,
        long_name=long_name,
    )

    template = ctx.load_template()
    fleets = load_node_templates(ctx, template, requested=fleet)
    mesh = preflight_key_data(ctx, no_fetch=no_fetch)
    with ctx.open_database(
        for_write=not dry_run, discard_extra_content=discard_extra_content
    ) as db:
        backend = resolve_backend(ctx, transport_opts)
        with (
            collect_notifications() as notices,
            device_session(ctx, backend, no_reconnect=no_reconnect) as session,
        ):
            result = run_provision(
                ctx,
                session,
                db,
                template,
                opts,
                transport=backend.transport,
                notifications=notices,
                mesh=mesh,
                fleets=fleets,
            )
            if result.template.sync_peers and not dry_run and not result.exit_code:
                sync_peers_after_provision(ctx, db, session, fleets=fleets.fleets)
        record = db.nodes.find(result.node_id)

    if result.exit_code:
        raise SystemExit(result.exit_code)
    if dry_run:
        hints = after_dry_run(command_again(), changes_device=not result.plan.is_empty)
    elif result.persisted:
        hints = after_provision(
            result.node_id.hex,
            reach=reach_options(),
            peers_sent=result.template.sync_peers,
            fleets=() if record is None or record.fleet else defined_fleets(ctx, managed=True),
        )
    else:
        return
    print_next(ctx, hints, json_output=json_output)

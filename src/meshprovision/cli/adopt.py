"""``mesh adopt`` -- read-only device inventory, recorded as an observed node.

This module MUST NOT reference ``apply_plan``, ``ReconnectingSession``,
``InPlaceSession``, ``device_session``, ``writeConfig``, or ``setOwner`` --
nothing here ever writes to a **device**. For a live device, it connects
through :func:`meshprovision.cli.transport.connected_with_progress`, a
plain connect/yield/close context manager (never a write-verification-
oriented session) that additionally prints progress and a heartbeat while
the connect is in flight, reads the device's live state via
:func:`meshprovision.provisioning.detect.read_live_config`, and builds an
:class:`~meshprovision.provisioning.adopt.AdoptionReport` through that
module's pure logic. With ``--from-backup``, no device is touched at
all -- the same :class:`~meshprovision.provisioning.detect.LiveConfig`
shape is built instead from an exported Meshtastic app config backup via
:func:`meshprovision.provisioning.backup.live_config_from_backup`, for a
node that cannot currently be reached.

Unlike ``cli/status.py`` -- which additionally guarantees the **live
database file** is never written to -- this module legitimately uses ``OdsDatabase``,
``NodeRepository``, ``KeyRepository``, ``ctx.open_database``, and
``upsert``: recording what was read from the device is this command's
whole purpose. The guarantee this module keeps is narrower than
``status.py``'s: never writes to the **device**, but (unless ``--dry-run``)
does write to the database.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import click

from meshprovision.cli.adopt_backup import read_backup_source
from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    new_node_id_callback,
    pass_cli,
)
from meshprovision.cli.db_discard import discard_extra_content_option, discarded_json
from meshprovision.cli.fleet_views import defined_fleets
from meshprovision.cli.help_format import MeshCommand
from meshprovision.cli.mesh_keycheck import NO_FETCH_HELP, adopt_mesh_lines, preflight_key_data
from meshprovision.cli.next_steps import command_again, print_next
from meshprovision.cli.provision_keys import admin_key_mismatch_hint
from meshprovision.cli.transport import (
    TransportOptions,
    connected_with_progress,
    resolve_backend,
    transport_options,
)
from meshprovision.crypto import keys as crypto_keys
from meshprovision.crypto import redact, weakkeys
from meshprovision.db import observed_keys, schema
from meshprovision.db.schema import KeyType, ManagementMode
from meshprovision.errors import (
    AdminKeyRotationRefusedError,
    AdoptionRefusedError,
    KeyMaterialError,
    NodeArchivedError,
)
from meshprovision.hints import after_adopt, after_dry_run
from meshprovision.nodeid import NodeId
from meshprovision.provisioning import adopt as adopt_mod
from meshprovision.provisioning import backup as backup_mod
from meshprovision.provisioning import connection, detect
from meshprovision.provisioning.device_notices import more_notifications_line
from meshprovision.provisioning.fromradio_capture import collect_notifications
from meshprovision.provisioning.pipeline import adopt_would_rotate_admin_key, node_key_admin_refs
from meshprovision.provisioning.renumbered import (
    refuse_key_held_elsewhere,
    refuse_renumbered,
)

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.config.template import TemplateConfig
    from meshprovision.db.keys import KeyRepository
    from meshprovision.db.nodes import NodeRepository
    from meshprovision.provisioning.device_notices import DeviceNotification

__all__ = ["adopt"]

_TRANSPORT_FLAG_NAMES = "--port/--ble-address/--ble-scan/--host/--interface"


def _duplicate_name_warnings(
    db_nodes: NodeRepository, *, live_node_id: str, short_name: str, long_name: str
) -> tuple[str, ...]:
    """Check a device's live names against every *other* active node in the database.

    Uses the same notion of a used name as name allocation: archived
    nodes are skipped (:meth:`~meshprovision.db.nodes.NodeRepository.used_short_names`
    frees a retired node's names) and names are compared by
    ``casefold()`` (:func:`~meshprovision.db.nodes.find_next_free_name`
    treats ``MT01`` and ``mt01`` as one name).

    Belongs in the CLI layer rather than
    :func:`meshprovision.provisioning.adopt.build_adoption_report`, which
    only ever sees one device's live config and has no
    :class:`~meshprovision.db.nodes.NodeRepository` access. Display-only:
    never persisted onto the :class:`~meshprovision.db.nodes.NodeRecord`
    itself.

    Args:
        db_nodes: The open :class:`~meshprovision.db.nodes.NodeRepository`.
        live_node_id: The adopted device's own ``node_id`` (hex), excluded
            from the comparison so a re-adopt never flags itself.
        short_name: The device's live ``short_name``.
        long_name: The device's live ``long_name``.

    Returns:
        One warning string per colliding other node/field.
    """
    warnings: list[str] = []
    for other in db_nodes.all():
        if other.node_id == live_node_id or other.is_archived:
            continue
        if short_name and other.short_name.casefold() == short_name.casefold():
            warnings.append(f"short_name {short_name!r} is already used by node {other.node_id}.")
        if long_name and other.long_name.casefold() == long_name.casefold():
            warnings.append(f"long_name {long_name!r} is already used by node {other.node_id}.")
    return tuple(warnings)


def _shared_unimported_admin_key_notes(
    db_nodes: NodeRepository, *, live_node_id: str, admin_keys: tuple[adopt_mod.LiveAdminKey, ...]
) -> tuple[str, ...]:
    """Check a device's live admin keys against every *other* node's unregistered keys.

    ``security.admin_key`` holding the *same* admin public key on many
    nodes is the normal, intended fleet setup -- one admin key, many
    nodes it can administer -- not the CVE-2025-52464 vendor
    key-cloning signature, which is two *devices* sharing their own
    node-identity keypair (a different check entirely; see
    :func:`meshprovision.db.verify._check_duplicate_keys`). This just
    nudges the operator to run ``mesh admin import`` for a key that has
    apparently never been given a real ref, by finding it still sitting,
    unregistered, on another node too. Belongs in the CLI layer, same
    reasoning as :func:`_duplicate_name_warnings`:
    :func:`meshprovision.provisioning.adopt.build_adoption_report` only
    ever sees one device's live config.

    Deliberately does **not** also compare against every ``other`` node's
    *registered* refs -- an earlier version did, and it was a bug, not
    an extra layer of rigor: ``admin_keys`` (via :func:`meshprovision.
    provisioning.adopt.classify_live_admin_keys`) is resolved against the
    exact same ``public_keys`` map ``other``'s registered material would
    be looked up in, so a live key that matches *any* registered material
    anywhere in the fleet has, by construction, already resolved to a
    non-``None`` :attr:`~meshprovision.provisioning.adopt.LiveAdminKey
    .preferred_ref` for *this* device too -- there is no possible input
    where that registered-material comparison could fire on a key this
    device doesn't already recognize as a known ref. In practice this
    made every legitimate ``template.admin_nodes``-shared admin key (the
    standard, intended way to authorize the same key on many nodes) trip
    a false alarm on nearly every adopt after the first. Comparing only
    against ``other``'s *unregistered* keys avoids this: that data
    source is node-scoped, not derived from the same global map, so it
    can genuinely differ between two nodes reporting the same
    still-unimported material. The same reasoning extends to the second
    tier below, which checks ``other.authorized_admin_keys`` for the
    ``observed-*`` ref this key would resolve to: a key already
    registered under a real ref is never *also* left sitting under an
    ``observed-*`` one (:func:`~meshprovision.provisioning.key_registry.
    adopt_canonical_ref` guarantees that on every node whenever a real ref
    is created), so this tier can only ever fire on genuinely
    still-unregistered material, exactly like the first.

    Both tiers are pure lookups against already-loaded rows -- run
    *before* this adopt's own keys are registered (see ``adopt()``'s
    write phase below), so a key observed on ``other`` via an earlier
    adopt is what they compare against, never this run's own writes.

    Args:
        db_nodes: The open :class:`~meshprovision.db.nodes.NodeRepository`.
        live_node_id: The adopted device's own ``node_id`` (hex), excluded
            from the comparison so a re-adopt never flags itself.
        admin_keys: The adopted device's live admin keys.

    Returns:
        One note string per live admin key found unimported on one or
        more other nodes, naming every such node.
    """
    notes: list[str] = []
    for key in admin_keys:
        observed_ref = observed_keys.observed_key_ref(key.material)
        other_node_ids: set[str] = set()
        for other in db_nodes.all():
            if other.node_id == live_node_id:
                continue
            if any(
                key.material == material for material in other.unregistered_admin_key_materials()
            ):
                other_node_ids.add(other.node_id)
            if observed_ref in other.authorized_admin_keys:
                other_node_ids.add(other.node_id)
        if not other_node_ids:
            continue
        sorted_ids = tuple(sorted(other_node_ids))
        notes.append(
            f"admin key {key.fingerprint} is also authorized, unimported, on "
            f"{len(sorted_ids)} other node(s) ({', '.join(sorted_ids)}); run `mesh admin "
            "import` to give it a real ref."
        )
    return tuple(notes)


def _key_overwrite_warnings(
    db_keys: KeyRepository,
    *,
    node_id_hex: str,
    node_public: bytes | None,
    node_private: bytes | None,
    channel: backup_mod.ChannelInfo | None,
) -> tuple[str, ...]:
    """Warn when this adopt would replace existing ``Keys`` sheet material.

    ``adopt()``'s write phase always upserts ``<node_id>_pub`` (and
    ``_priv`` when the device's private key is proven) and, with ``--from-backup``, a
    ``<node_id>_psk`` -- a wholesale replace with no comparison against
    what is already stored. That is silent data loss for a re-keyed,
    re-flashed, or spoofed device (the old ``_priv`` row is the only copy
    of that private key that exists anywhere once the device has moved
    on) or for a ``--from-backup`` channel PSK. Computed from already-open
    repositories, before any write, so it runs -- and is visible -- on
    ``--dry-run`` too, the one place an operator could still act on it.

    Args:
        db_keys: The open :class:`~meshprovision.db.keys.KeyRepository`.
        node_id_hex: The adopted device's own ``node_id`` (hex).
        node_public: The device's live public key, or ``None``.
        node_private: The device's live private key when it is proven to
            derive ``node_public`` (``AdoptionReport.own_private_key_captured``
            -- the only case ``persist_adoption`` writes ``_priv``), else
            ``None``, so an unproven key is never claimed to overwrite the
            row (never logged; only ever reduced to a fingerprint below).
        channel: The backup's decoded channel, or ``None``.

    Returns:
        One warning string per ref whose existing material differs from
        what this adopt would write. Silent (as today) when a ref has no
        existing row, or when the existing and new material agree.
    """
    checks: tuple[tuple[str, bytes | None], ...] = (
        (schema.ref_for(node_id_hex, KeyType.ADMIN_PUBLIC), node_public),
        (schema.ref_for(node_id_hex, KeyType.ADMIN_PRIVATE), node_private),
    )
    if channel is not None:
        checks = (*checks, (f"{node_id_hex}_psk", channel.psk))
    warnings: list[str] = []
    for ref, new_material in checks:
        if new_material is None:
            continue
        existing = db_keys.find(ref)
        if existing is None:
            continue
        try:
            old_material = existing.material()
        except KeyMaterialError:
            continue
        if old_material != new_material:
            warnings.append(
                f"{ref} already holds different key material "
                f"({redact.fingerprint(old_material)}); this adopt will overwrite it "
                f"with {redact.fingerprint(new_material)}."
            )
    return tuple(warnings)


def _render_admin_key_lines(
    report: adopt_mod.AdoptionReport,
    *,
    show_admin_keys: bool,
    node_id_hex: str,
    own_public_key: bytes | None,
) -> tuple[str, ...]:
    """Render the human-mode lines describing admin keys about to be auto-registered.

    Unless ``--dry-run``, ``adopt()``'s write phase files every
    *unregistered* one of these keys under a synthetic ``observed-*`` ref
    (see :mod:`meshprovision.db.observed_keys`) so it always
    resolves to a real ``Keys`` sheet row -- these lines describe that,
    and give the operator the ``mesh admin import`` command that renames
    the synthetic ref to a real one once the key's true owner is known.

    A live admin key equal to ``own_public_key`` is excluded from that:
    it is this node's own key (the standard single-admin-node fleet
    layout), and this same adopt's own-keypair registration always files
    it as ``f"{node_id_hex}_pub"`` -- never a synthetic ref -- regardless
    of whether ``report.admin_keys``' pre-write classification found it
    already registered. Stating the synthetic-ref outcome for it would be
    wrong even when its ``key.refs`` happens to be empty at report-build
    time. See Round 35's adopt-flow review, Finding 2.

    Args:
        report: The adoption report to render.
        show_admin_keys: Whether ``--show-admin-keys`` was passed.
        node_id_hex: The adopted device's own ``node_id`` (hex).
        own_public_key: The device's own live public key, or ``None``.

    Returns:
        A self-admin line for a live key equal to ``own_public_key``, if
        any; then one line per remaining unregistered key when
        ``show_admin_keys`` is set (or, for a key whose material is not
        exactly 32 bytes -- reachable from a device reporting malformed
        data, ``detect.py`` applies no length check -- a ``#``-prefixed
        line noting it can't be rendered or registered at all, rather
        than a crash or a silently wrong encoding; the report's own
        warnings already flag the malformed key separately); otherwise a
        single count hint line for the remaining well-formed keys, or
        nothing when there is no self-admin key and no such key remains.
    """
    self_admin_lines: list[str] = []
    unregistered: list[adopt_mod.LiveAdminKey] = []
    for key in report.admin_keys:
        if own_public_key is not None and key.material == own_public_key:
            self_admin_lines.append(
                f"admin key {key.fingerprint} is this node's own public key; it will be "
                f"registered as {node_id_hex + '_pub'!r}, not a synthetic observed-* ref."
            )
            continue
        if not key.refs:
            unregistered.append(key)

    if not unregistered:
        return tuple(self_admin_lines)
    if show_admin_keys:
        lines: list[str] = []
        for key in unregistered:
            try:
                encoded = crypto_keys.encode_key(key.material)
            except KeyMaterialError:
                lines.append(
                    f"# admin key {key.fingerprint}: cannot render an import command "
                    "(malformed key material); it will not be registered either"
                )
                continue
            observed_ref = observed_keys.observed_key_ref(key.material)
            lines.append(
                f"admin key {key.fingerprint} will be filed under {observed_ref!r}; "
                f"rename it once its owner is known: `mesh admin import <REF>={encoded}`"
            )
        return (*self_admin_lines, *lines)
    # A malformed key is not filed (see above), so it is not counted either.
    fileable = [key for key in unregistered if len(key.material) == crypto_keys.X25519_KEY_SIZE]
    if not fileable:
        return tuple(self_admin_lines)
    return (
        *self_admin_lines,
        f"{len(fileable)} admin key(s) will be filed under a synthetic observed-* ref "
        "in the Keys sheet; re-run with --show-admin-keys for import commands to rename them.",
    )


def _own_keypair_warnings(
    live: detect.LiveConfig, *, known_bad: frozenset[bytes]
) -> tuple[str, ...]:
    """Audit a node's own public (and, when reported, private) key.

    Covers both a live device and a ``.cfg``/``.yaml`` backup, either of
    which may report the node's private key alongside its public one.
    When both are present, :func:`~meshprovision.crypto.weakkeys.
    audit_keypair` covers the structural/blocklist battery and the
    public-derived-from-private consistency check (firmware issue
    #7449) in one call; when only the public key is present,
    :func:`~meshprovision.crypto.weakkeys.audit_public_key` covers the
    structural/blocklist battery alone.

    Args:
        live: The node's normalized live configuration, from a live
            device or a backup.
        known_bad: The loaded weak-key blocklist.

    Returns:
        Zero or one warning line. Silently does nothing when no public
        key is present (nothing to audit) or the key material is
        malformed (already surfaced elsewhere;
        :func:`~meshprovision.crypto.weakkeys.audit_keypair` and
        :func:`~meshprovision.crypto.weakkeys.audit_public_key`
        themselves raise on a non-32-byte key, which
        :mod:`meshprovision.provisioning.detect` never guarantees).
    """
    public = live.security.public_key
    private = live.security.private_key
    if public is None:
        return ()
    try:
        if private is not None:
            audit = weakkeys.audit_keypair(
                private, public, node_id=live.node_id.display, known_bad=known_bad
            )
        else:
            audit = weakkeys.audit_public_key(
                public, node_id=live.node_id.display, known_bad=known_bad
            )
    except KeyMaterialError:
        return ()
    if not audit.findings:
        return ()
    if private is not None:
        return (f"the node's own keypair failed the weak-key audit: {audit.summary()}",)
    return (f"the node's own public key failed the weak-key audit: {audit.summary()}",)


def _refuse_admin_key_rotation(
    db_keys: KeyRepository,
    db_nodes: NodeRepository,
    *,
    template: TemplateConfig,
    live: detect.LiveConfig,
    own_private_secret: redact.SecretBytes | None,
) -> None:
    """Refuse an adopt that would silently rotate an admin-bearing node's key.

    Mirrors the ``mesh provision``/``mesh admin bootstrap`` refusal added
    for the same root cause (see :class:`~meshprovision.errors.
    AdminKeyRotationRefusedError`), but reached from a completely
    different write path: ``adopt()``'s persistence tail
    (:func:`~meshprovision.provisioning.adopt.persist_adoption`) upserts
    ``<hex>_pub``/``<hex>_priv`` unconditionally, gated only by the
    archived/TEMPLATE checks above (and, for TEMPLATE, only by
    ``--force``) -- neither of which stops an impostor device from
    silently replacing an admin node's key, and ``--force`` is exactly
    the kind of flag-based bypass this refusal must not have. Called
    before :func:`~meshprovision.provisioning.adopt.build_adoption_report`
    so it precedes the ``--dry-run`` output and the confirmation prompt,
    and before any write.

    Deliberately does **not** apply :func:`~meshprovision.provisioning.
    pipeline.node_key_admin_refs`'s secondary "1b" check (a live key
    claiming *another* ref's material outright) that ``mesh provision``
    additionally runs: ``mesh adopt``'s own
    :func:`~meshprovision.provisioning.key_registry.adopt_canonical_ref`
    is material-preserving, so a device whose own key matches an
    ``observed-*`` ref it is about to canonicalize is the intended
    outcome, not a takeover.

    Args:
        db_keys: The open :class:`~meshprovision.db.keys.KeyRepository`.
        db_nodes: The open :class:`~meshprovision.db.nodes.NodeRepository`.
        template: The validated provisioning template.
        live: The device's (or backup's) normalized live configuration.
        own_private_secret: The device's live-reported private key,
            still wrapped, or ``None``. Only ever unwrapped here, in
            memory, to run :func:`~meshprovision.crypto.keys.
            public_key_matches`; never logged or persisted by this
            function.

    Raises:
        AdminKeyRotationRefusedError: If the node's recorded ``<hex>_pub``
            row currently backs an authorized admin key, and persisting
            what ``live`` reports would change either the recorded public
            or private key material. See
            :func:`~meshprovision.provisioning.pipeline.
            adopt_would_rotate_admin_key` for exactly what counts as a
            change. Carries a redacted fingerprint (never raw key
            material) and a hint pointing at the out-of-band ``mesh admin
            import --overwrite`` rotation flow.
    """
    admin_refs = node_key_admin_refs(live.node_id, keys=db_keys, nodes=db_nodes, template=template)
    if not admin_refs:
        return

    own_pub_record = db_keys.find(schema.ref_for(live.node_id.hex, KeyType.ADMIN_PUBLIC))
    if own_pub_record is None:  # pragma: no cover - node_key_admin_refs already checked this
        return
    db_public_key = own_pub_record.material()
    live_public_key = live.security.real_public_key
    live_private_key = own_private_secret.reveal() if own_private_secret is not None else None

    if not adopt_would_rotate_admin_key(
        db_public_key=db_public_key,
        db_has_private_key=(
            db_keys.find(schema.ref_for(live.node_id.hex, KeyType.ADMIN_PRIVATE)) is not None
        ),
        live_public_key=live_public_key,
        live_private_key=live_private_key,
    ):
        return

    reported_fingerprint = (
        redact.fingerprint(live_public_key) if live_public_key is not None else "<unknown>"
    )
    hint = admin_key_mismatch_hint(
        live.node_id.hex, live_public_key, db_keys.public_key_map(), rerun="mesh adopt"
    )

    raise AdminKeyRotationRefusedError(
        f"{live.node_id.display}'s key would change while it backs authorized admin "
        f"key(s): {', '.join(admin_refs)}.",
        reason="adopt",
        admin_refs=admin_refs,
        reported_fingerprint=reported_fingerprint,
        hint=hint,
    )


@click.command(name="adopt", cls=MeshCommand, context_settings=CONTEXT_SETTINGS)
@transport_options
@click.option(
    "--from-backup",
    "backup_paths",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    metavar="PATH",
    help=(
        "Adopt from an exported Meshtastic app config backup instead of a device -- "
        f"mutually exclusive with {_TRANSPORT_FLAG_NAMES}. Repeatable: pass a .cfg/.yaml "
        "profile and/or a node-db JSON export; format is auto-detected."
    ),
)
@click.option(
    "--node-id",
    "node_id_opt",
    default=None,
    callback=new_node_id_callback,
    metavar="ID",
    help="Authoritative node id for --from-backup: 8 hex digits, '!'-prefixed, or decimal.",
)
@click.option(
    "--no-lookup",
    is_flag=True,
    default=False,
    help="With --from-backup, skip the loranet long-name lookup used to suggest --node-id.",
)
@click.option("--no-fetch", is_flag=True, default=False, help=NO_FETCH_HELP)
@click.option(
    "--no-channel-psk",
    is_flag=True,
    default=False,
    help="With --from-backup, do not record the channel PSK decoded from channel_url.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Print the report without writing to the database.",
)
@click.option("-y", "--yes", is_flag=True, default=False, help="Assume yes to every confirmation.")
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@discard_extra_content_option
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Re-adopt (demote) a node that is currently template-managed.",
)
@click.option(
    "--show-admin-keys",
    is_flag=True,
    default=False,
    help=(
        "Include paste-ready `mesh admin import` commands / raw base64 for unregistered admin keys."
    ),
)
@pass_cli
@handle_cli_errors
def adopt(
    ctx: CliContext,
    *,
    port: str | None,
    ble_address: str | None,
    ble_scan: bool,
    host: str | None,
    interface: str | None,
    timeout: int,
    ble_scan_timeout: float,
    backup_paths: tuple[Path, ...],
    node_id_opt: NodeId | None,
    no_lookup: bool,
    no_fetch: bool,
    no_channel_psk: bool,
    dry_run: bool,
    yes: bool,
    json_output: bool,
    discard_extra_content: bool,
    force: bool,
    show_admin_keys: bool,
) -> None:
    """Inventory an already-configured device and record it as observed.

    Connects to a device over serial, BLE, or TCP strictly read-only,
    reads its live configuration, and -- unless ``--dry-run`` -- persists
    the result in the database with ``management=observed``. Never diffs
    against or writes to the device; a later ``mesh provision --enroll``
    is required before the node is touched by template enforcement.

    With ``--from-backup``, no device is touched at all: the same report
    and write path is driven instead by an exported Meshtastic app config
    backup (a ``.cfg``/``.yaml`` ``DeviceProfile``, a node-db JSON export,
    or one of each), for a node the operator owns but cannot currently
    reach. A backup never asserts its own node id with authority, so one
    must be resolved from ``--node-id``, a ``Keys`` sheet public-key match,
    or a paired node-db export's ``myNodeNum``; a bare long-name match is
    only ever offered as a hint, never used to adopt.

    Note:
        The node id is resolved by :func:`~meshprovision.cli.adopt_backup.resolve_node_id`.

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
        backup_paths: Backup file(s) to adopt from, from ``--from-backup``.
            Empty means adopt from a live device, as before.
        node_id_opt: The ``--node-id`` value, already parsed by
            :func:`~meshprovision.cli.common.new_node_id_callback`, or ``None``.
        no_lookup: Whether to skip the loranet long-name suggestion, from
            ``--no-lookup``.
        no_fetch: Whether the mesh key check uses stored data only (asks
            lorastats nothing), from ``--no-fetch``. Unrelated to ``--no-lookup``.
        no_channel_psk: Whether to skip recording a decoded channel PSK,
            from ``--no-channel-psk``.
        dry_run: Whether to skip the database write, from ``--dry-run``.
        yes: Whether to assume yes to confirmations, from ``-y``/``--yes``.
        json_output: Whether to emit JSON, from ``--json``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        force: Whether to allow re-adopting (demoting) a template-managed
            node, and to proceed despite conflicting ``--from-backup``
            node-id evidence, from ``--force``. Does **not** bypass the
            admin-key-rotation refusal below -- a node whose recorded key
            backs an authorized admin key still refuses outright, with no
            override flag; see ``AdminKeyRotationRefusedError``.
        show_admin_keys: Whether to print import-ready admin key material,
            from ``--show-admin-keys``.

    Raises:
        click.UsageError: If ``--from-backup`` is combined with a
            transport flag, if ``--node-id`` is passed without
            ``--from-backup``, or if ``--from-backup`` is given more than
            one profile file or more than one node-db file.
        meshprovision.errors.BackupParseError: If a ``--from-backup`` file
            cannot be read or parsed, or two backup files disagree about
            which node they describe.
        NodeIdentityError: If ``--from-backup``'s node id cannot be
            resolved, or resolves ambiguously and ``--force`` was not
            passed. See
            :func:`~meshprovision.cli.adopt_backup.resolve_node_id`.
        NodeArchivedError: If the node's database record was archived
            via ``mesh db forget`` -- not bypassable with ``--force``.
        NodeRenumberedError: If the node has no row under its id but its
            public key is exactly one row's, or it holds the pending
            keypair of a live row, and its id derives from that key
            (firmware >= 2.8 renumbered it) -- not bypassable with
            ``--force``; the hint names the ``mesh db renumber`` command.
        AdoptionRefusedError: If the node's database record is already
            ``management=template`` and ``--force`` was not passed.
        AdminKeyRotationRefusedError: If the node's recorded key currently
            backs an authorized admin key and persisting what the device
            (or backup) reports would change that key. Not bypassable
            with ``--force``; see ``docs/security.md``, "Rotating an
            admin node's key".
        click.Abort: If the operator declines the confirmation prompt.
    """
    transport_given = any((port, ble_address, ble_scan, host, interface))
    if backup_paths and transport_given:
        raise click.UsageError(f"--from-backup cannot be combined with {_TRANSPORT_FLAG_NAMES}.")
    if not backup_paths:
        backup_only = [
            flag
            for flag, given in (
                ("--node-id", node_id_opt is not None),
                ("--no-lookup", no_lookup),
                ("--no-channel-psk", no_channel_psk),
            )
            if given
        ]
        if backup_only:
            raise click.UsageError(
                f"{', '.join(backup_only)} only applies together with --from-backup."
            )

    ctx = ctx.with_assume_yes(yes)
    template = ctx.load_template()
    mesh = preflight_key_data(ctx, no_fetch=no_fetch)

    with ctx.open_database(
        for_write=not dry_run, discard_extra_content=discard_extra_content
    ) as db:
        known_bad = ctx.known_bad_keys()
        channel: backup_mod.ChannelInfo | None = None
        fixed_position: backup_mod.FixedPosition | None = None
        extra_warnings: tuple[str, ...] = ()
        notifications: tuple[DeviceNotification, ...] = ()
        admin_keys_reported = True

        if backup_paths:
            source = read_backup_source(
                ctx,
                backup_paths,
                db_keys=db.keys,
                db_nodes=db.nodes,
                node_id_opt=node_id_opt,
                no_lookup=no_lookup,
                force=force,
                no_channel_psk=no_channel_psk,
            )
            live = source.live
            fixed_position = source.fixed_position
            channel = source.channel
            extra_warnings = source.warnings
            admin_keys_reported = source.reports_admin_keys
        else:
            transport_opts = TransportOptions(
                interface=connection.Transport(interface) if interface is not None else None,
                port=port,
                ble_address=ble_address,
                ble_scan=ble_scan,
                host=host,
                timeout=timeout,
                ble_scan_timeout=ble_scan_timeout,
            )
            backend = resolve_backend(ctx, transport_opts)

            with collect_notifications() as notices, connected_with_progress(ctx, backend) as iface:
                live = detect.read_live_config(iface)
            notifications = notices.notifications
            if notices.dropped:
                extra_warnings = (more_notifications_line(notices.dropped),)

        extra_warnings = (*extra_warnings, *_own_keypair_warnings(live, known_bad=known_bad))

        existing = db.nodes.find(live.node_id)
        if existing is None:
            refuse_renumbered(live, nodes=db.nodes, keys=db.keys, db_path=db.path)
            refuse_key_held_elsewhere(live, nodes=db.nodes, keys=db.keys)
        if existing is not None and existing.is_archived:
            raise NodeArchivedError(
                f"Node {live.node_id.display} was archived via `mesh db forget`.",
                node_id=live.node_id.display,
            )
        if existing is not None and existing.management is ManagementMode.TEMPLATE and not force:
            raise AdoptionRefusedError(
                f"Node {live.node_id.display} is template-managed; mesh adopt "
                "refuses to overwrite it.",
                node_id=live.node_id.display,
            )

        own_private_secret = live.security.real_private_key
        _refuse_admin_key_rotation(
            db.keys,
            db.nodes,
            template=template,
            live=live,
            own_private_secret=own_private_secret,
        )
        adopt_mod.check_stale_private_key(db.keys, live)
        mesh_warnings, mesh_json = adopt_mesh_lines(ctx, mesh, live)
        extra_warnings = (*extra_warnings, *mesh_warnings)

        public_keys = db.keys.public_key_map()
        report = adopt_mod.build_adoption_report(
            live,
            existing=existing,
            public_keys=public_keys,
            template=template,
            known_bad=known_bad,
        )
        if backup_paths:
            report = dataclasses.replace(
                report,
                source=f"backup: {', '.join(str(path) for path in backup_paths)}",
                gps_lat=fixed_position.latitude if fixed_position is not None else None,
                gps_lon=fixed_position.longitude if fixed_position is not None else None,
                gps_alt=fixed_position.altitude if fixed_position is not None else None,
                channel_name_to_record=channel.name if channel is not None else None,
                warnings=(*report.warnings, *extra_warnings),
                admin_keys_reported=admin_keys_reported,
            )
        else:
            report = dataclasses.replace(
                report,
                warnings=(*report.warnings, *extra_warnings),
                device_notifications=notifications,
            )

        duplicate_warnings = _duplicate_name_warnings(
            db.nodes,
            live_node_id=live.node_id.hex,
            short_name=report.short_name,
            long_name=report.long_name,
        )
        duplicate_admin_key_warnings = _shared_unimported_admin_key_notes(
            db.nodes, live_node_id=live.node_id.hex, admin_keys=report.admin_keys
        )
        overwrite_warnings = _key_overwrite_warnings(
            db.keys,
            node_id_hex=live.node_id.hex,
            node_public=live.security.real_public_key,
            node_private=(
                own_private_secret.reveal()
                if own_private_secret is not None and report.own_private_key_captured
                else None
            ),
            channel=channel,
        )

        if json_output:
            payload = report.to_json_dict(show_key_material=show_admin_keys)
            payload["warnings"] = [
                *report.warnings,
                *duplicate_warnings,
                *duplicate_admin_key_warnings,
                *overwrite_warnings,
            ]
            payload["discarded_extra_content"] = discarded_json(db.discarded)
            payload["mesh_key_check"] = None if mesh_json is None else dict(mesh_json)
            echo_json(payload)
        else:
            for line in report.describe():
                ctx.info(line)
            for warning in duplicate_warnings:
                ctx.warn(warning)
            for warning in duplicate_admin_key_warnings:
                ctx.warn(warning)
            for warning in overwrite_warnings:
                ctx.warn(warning)
            for line in _render_admin_key_lines(
                report,
                show_admin_keys=show_admin_keys,
                node_id_hex=live.node_id.hex,
                own_public_key=live.security.real_public_key,
            ):
                ctx.info(line)

        if dry_run:
            if not json_output:
                # A dry run's report is its whole result.
                ctx.require_report_written()
            again = after_dry_run(command_again(), changes_device=False)
            print_next(ctx, again, json_output=json_output)
            return

        demoting = existing is not None and existing.management is ManagementMode.TEMPLATE
        if demoting:
            question = (
                f"Node {live.node_id.display} is currently template-managed; re-adopting "
                "will mark it observed, and mesh provision will not manage it again until "
                "it is re-enrolled with --enroll. Continue?"
            )
        else:
            question = f"Record {live.node_id.display}'s current state in the database?"
        if not ctx.confirm(question, default=False):
            raise click.Abort()

        now = datetime.now(tz=UTC)

        adopt_mod.persist_adoption(
            report, live, nodes=db.nodes, keys=db.keys, channel=channel, now=now
        )
        adopted = db.nodes.find(live.node_id)

    if not json_output:
        ctx.info(f"Recorded {live.node_id.display} as observed.")
        hints = after_adopt(
            live.node_id.hex,
            in_fleet=adopted is not None and bool(adopted.fleet),
            fleets=defined_fleets(ctx),
        )
        print_next(ctx, hints)

"""Key custody for ``mesh provision``: which keypair to write, and how it is recorded.

Split out of :mod:`meshprovision.cli.provision` for size, with no change in
behavior: choosing the keypair to send (:func:`select_keypair`, which draws
a fresh one through :func:`fresh_node_keypair`), the origin
recorded for the node's own key (:func:`node_key_origin`), registering an
operator-named admin alias (:func:`register_admin_alias`), filling a
proven private key into an out-of-band-rotated record
(:func:`capture_proven_private_key`), the operator-facing hint on an
admin-key-rotation refusal (:func:`finalize_admin_key_rotation_error`), and
leaving out of the plan the ``admin_nodes`` entry a ``mesh admin bootstrap``
is about to register (:func:`template_for_bootstrap`).
:mod:`meshprovision.cli.provision` imports and uses them; nothing here
imports from it, or from any other command module.

Secret hygiene: as in :mod:`meshprovision.cli.provision`, nothing here ever
prints/logs a base64 key or raw key bytes; identification always goes
through :func:`meshprovision.crypto.redact.fingerprint`.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import UTC, datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple

from meshprovision.crypto import keys as crypto_keys
from meshprovision.crypto.redact import SecretBytes, fingerprint
from meshprovision.crypto.weakkeys import DUPLICATE_KEY_REASON, MESH_CLONE_KEY_REASON
from meshprovision.db import observed_keys, schema
from meshprovision.db.keys import KeyRecord
from meshprovision.db.schema import KeyOrigin, KeyType
from meshprovision.errors import (
    AdminKeyRotationRefusedError,
    KeyMaterialError,
    LockdownRefusedError,
    PlanConflictError,
)
from meshprovision.nodeid import NodeId, is_reserved_id, key_derived_id
from meshprovision.provisioning import detect
from meshprovision.provisioning import plan as plan_mod
from meshprovision.provisioning.key_registry import adopt_canonical_ref
from meshprovision.provisioning.plan_admin_keys import KeyPlan

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.config.template import TemplateConfig
    from meshprovision.db.keys import KeyRepository
    from meshprovision.db.nodes import NodeRepository

__all__ = [
    "KEYGEN_ATTEMPTS",
    "BootstrapTemplate",
    "admin_key_mismatch_hint",
    "capture_proven_private_key",
    "finalize_admin_key_rotation_error",
    "fresh_node_keypair",
    "node_key_origin",
    "refuse_other_node_ref",
    "register_admin_alias",
    "renumbering_bootstrap_note",
    "select_keypair",
    "taken_node_ids",
    "template_for_bootstrap",
]

KEYGEN_ATTEMPTS: Final[int] = 16
"""How many keypairs :func:`fresh_node_keypair` draws before giving up."""


class BootstrapTemplate(NamedTuple):
    """What :func:`template_for_bootstrap` hands the plan, and the note it owes the operator."""

    template: TemplateConfig
    note: str | None


def template_for_bootstrap(
    template: TemplateConfig, keys: KeyRepository, admin_ref: str | None
) -> BootstrapTemplate:
    """Leave out the ``admin_nodes`` entry a ``mesh admin bootstrap --ref`` registers.

    The quick start lists ``ADMIN1`` in ``admin_nodes`` and then runs
    ``mesh admin bootstrap --ref ADMIN1``, which is what creates the
    ``ADMIN1_pub`` row. Resolving the template first refused that run
    (:class:`~meshprovision.errors.AdminRefUnresolvedError`), naming the
    bootstrap itself as the fix. Only the entry equal to ``admin_ref`` is
    left out, and only while it has no ``Keys`` row. When another entry
    has no ``Keys`` row either, every entry is left out: refusing would
    send the operator to bootstrap that one, which refused the same way,
    and a partial list would revoke the keys of the admins not yet
    registered. An empty ``admin_nodes`` is what the admin-key rule reads
    as "no opinion": the device's current admin keys are kept, never
    cleared (see :mod:`meshprovision.provisioning.plan_admin_keys`). A
    template asking for ``security.is_managed`` with nothing left is
    refused here, before the lockdown gate would refuse it less clearly.

    Nothing is printed: the caller prints :attr:`BootstrapTemplate.note`
    only once every refusal before the plan is shown has passed.

    Args:
        template: The validated provisioning template.
        keys: The key repository.
        admin_ref: ``mesh admin bootstrap``'s ``--ref``; ``None`` for
            ``mesh provision`` and a bootstrap without ``--ref``.

    Returns:
        ``template`` itself and no note, or a copy whose ``admin_nodes``
        lacks ``admin_ref`` (or is empty, see above) and the note saying so.

    Raises:
        LockdownRefusedError: If no ``admin_nodes`` entry is left and the
            template sets ``security.is_managed``.
    """
    if (
        admin_ref is None
        or admin_ref not in template.admin_nodes
        or keys.find(schema.ref_for(admin_ref, KeyType.ADMIN_PUBLIC)) is not None
    ):
        return BootstrapTemplate(template, None)
    others = tuple(ref for ref in template.admin_nodes if ref != admin_ref)
    unregistered = tuple(
        ref for ref in others if keys.find(schema.ref_for(ref, KeyType.ADMIN_PUBLIC)) is None
    )
    remaining = () if unregistered else others
    if not remaining and template.security.is_managed:
        raise _bootstrap_lockdown_refusal(admin_ref, unregistered)
    return BootstrapTemplate(
        template.model_copy(update={"admin_nodes": remaining}),
        _bootstrap_note(admin_ref, remaining, unregistered),
    )


_NEXT_RUN_REPLACES: Final[str] = (
    "authorizes the admin_nodes keys and removes every other admin key: register any key "
    "you want to keep with `mesh admin import <REF>=<BASE64>` and list it in admin_nodes"
)


def _bootstrap_lockdown_refusal(
    admin_ref: str, unregistered: Sequence[str]
) -> LockdownRefusedError:
    """Build the refusal of an ``is_managed`` bootstrap that would authorize no admin key.

    Args:
        admin_ref: The ``--ref`` this bootstrap registers.
        unregistered: The other ``admin_nodes`` entries with no ``Keys`` row.

    Returns:
        The refusal to raise.
    """
    if unregistered:
        why = (
            f"admin_nodes entries {', '.join(unregistered)} have no Keys row yet either, so "
            "this bootstrap authorizes no admin key"
        )
    else:
        why = f"admin_nodes names only {admin_ref}, which this bootstrap is about to register"
    return LockdownRefusedError(
        f"is_managed=true, and {why}: locking this node now would leave nobody able to "
        "administer it.",
        reason="no_admin_keys",
        hint=(
            "Bootstrap it with security.is_managed set to false, then lock nodes down "
            "with `mesh provision --allow-lockdown`."
        ),
    )


_WEAK_KEY_REMOVED: Final = "any key that fails the weak-key audit"
"""What a bootstrap that plans no admin keys still removes (see :func:`_bootstrap_note`)."""


def _bootstrap_note(admin_ref: str, remaining: Sequence[str], unregistered: Sequence[str]) -> str:
    """Build the note telling the operator which admin keys a bootstrap leaves as they are.

    Args:
        admin_ref: The ``--ref`` this bootstrap registers.
        remaining: The ``admin_nodes`` entries the plan still authorizes.
        unregistered: The other ``admin_nodes`` entries with no ``Keys`` row.

    Returns:
        The note.
    """
    if remaining:
        kept = "this node's admin keys follow the other admin_nodes entries: " + ", ".join(
            remaining
        )
    elif unregistered:
        kept = (
            f"admin_nodes entries {', '.join(unregistered)} have no Keys row yet either, so "
            "this node's current admin keys are left as they are (none authorized; "
            f"{_WEAK_KEY_REMOVED} is still removed, and no other). Once every admin_nodes "
            "entry is registered, "
            f"run `mesh provision` on this node: it {_NEXT_RUN_REPLACES}"
        )
    else:
        kept = (
            "no other admin_nodes entry is left, so this node's current admin keys are kept "
            f"for this run only ({_WEAK_KEY_REMOVED} is still removed). The next `mesh "
            f"provision` or bootstrap of this node {_NEXT_RUN_REPLACES}"
        )
    return f"{_registers_head(admin_ref)}{kept}."


def _registers_head(admin_ref: str) -> str:
    """The start of :func:`_bootstrap_note`: what this bootstrap does with ``admin_ref``."""
    return (
        f"admin_nodes entry {admin_ref} has no Keys row yet: this bootstrap registers it, "
        "so it is not authorized on this node; "
    )


def renumbering_bootstrap_note(note: str, admin_ref: str) -> str:
    """Reword a bootstrap note for ``--ref <this node's id>`` on a run that renumbers it.

    Firmware 2.8 changes the node id when the bootstrap writes the new key, and
    the keys are filed under the new id, so the entry is not registered at all.

    Args:
        note: The note :func:`template_for_bootstrap` returned.
        admin_ref: The ``--ref``, equal to the node's id before this run.

    Returns:
        The note, saying so instead of "this bootstrap registers it".
    """
    return note.replace(
        _registers_head(admin_ref),
        f"admin_nodes entry {admin_ref} has no Keys row yet: {admin_ref} is this node's "
        "id; firmware 2.8 changes it when this bootstrap writes the new key, and the keys "
        f"are filed under the new id the run prints at the end, not under {admin_ref}: "
        "change admin_nodes to that id. Until then it is not authorized on this node; ",
        1,
    )


def refuse_other_node_ref(admin_ref: str | None, node_id: NodeId) -> None:
    """Refuse a ``--ref`` that is a node id other than the connected device's.

    Keys filed under a node id belong to that node: ``<OTHER>_pub`` holding
    this device's key reads as a second node holding the same key (the
    CVE-2025-52464 clone signature) to ``mesh db verify`` and every later run.

    Args:
        admin_ref: ``mesh admin bootstrap``'s ``--ref``, or ``None``.
        node_id: The connected device's current id.

    Raises:
        PlanConflictError: If ``admin_ref`` is a canonical node id other
            than ``node_id``. Raised before anything is written.
    """
    if (
        admin_ref is None
        or admin_ref == node_id.hex
        or not schema.is_canonical_node_owner(admin_ref)
    ):
        return
    raise PlanConflictError(
        f"--ref {admin_ref} is a node id, and the connected device is "
        f"{node_id.display}: its keys filed under {admin_ref} would read as another node "
        "holding the same key (a key clone, to `mesh db verify` and every later run).",
        field="--ref",
        hint=(
            f"List this device's own id ({node_id.hex}) in the template's admin_nodes and "
            f"run `mesh admin bootstrap --ref {node_id.hex}`, or pick a name such as ADMIN1 "
            "for both. On firmware >= 2.8 a bootstrap that writes a new key changes the "
            "node id: list the id it prints at the end instead."
        ),
    )


def taken_node_ids(nodes: NodeRepository, keys: KeyRepository, *, own: NodeId) -> frozenset[NodeId]:
    """Collect the ids a fresh key's derived id must not be: every other id the database uses.

    Args:
        nodes: The node repository.
        keys: The key repository.
        own: The node being provisioned (its own id is no clash).

    Returns:
        Every ``Nodes`` row's id and every ``Keys`` row owner that is a node
        id (a key filed under a node id with no row would still block the
        save after a firmware 2.8 renumber), archived rows included, except
        ``own``.
    """
    owners = (record.owner_node_id for record in keys.all())
    taken = {record.node for record in nodes.all()} | {
        NodeId.from_hex(owner) for owner in owners if schema.is_canonical_node_owner(owner)
    }
    return frozenset(taken - {own})


def fresh_node_keypair(
    taken: Collection[NodeId],
    *,
    generate: Callable[[], crypto_keys.KeyPair] = crypto_keys.generate_keypair,
    attempts: int = KEYGEN_ATTEMPTS,
) -> crypto_keys.KeyPair:
    """Generate a node keypair whose key-derived id is free to use.

    Firmware >= 2.8 renumbers a node to the id derived from its key
    (:func:`~meshprovision.nodeid.key_derived_id`) without checking it,
    so a key whose derived id is reserved, or already another database
    row's, is drawn again. Firmware-agnostic: an older node keeps its id
    and the extra draw costs nothing.

    Args:
        taken: The ids of the database's other rows.
        generate: The keypair generator, injectable for tests.
        attempts: How many keypairs to draw at most.

    Returns:
        The first keypair drawn whose derived id is neither reserved nor
        in ``taken``.

    Raises:
        KeyMaterialError: If none of ``attempts`` draws had a usable id
            (with a working generator, practically never).
    """
    for _ in range(attempts):
        keypair = generate()
        derived = key_derived_id(keypair.public)
        if not is_reserved_id(derived) and derived not in taken:
            return keypair
    raise KeyMaterialError(
        f"No usable node keypair in {attempts} draws: every key-derived id was reserved "
        "or already in the database",
        reason="no usable key-derived node id",
    )


def select_keypair(
    change_plan: plan_mod.ChangePlan,
    live: detect.LiveConfig,
    *,
    taken: Collection[NodeId] = (),
) -> crypto_keys.KeyPair | None:
    """Choose the keypair (if any) to apply for the node's key plan.

    Args:
        change_plan: The plan being applied.
        live: The device's live-read configuration, consulted when the
            plan adopts the device's own already-existing keypair.
        taken: The ids of the database's other rows, which a fresh key's
            derived id must avoid (see :func:`fresh_node_keypair`).

    Returns:
        A freshly generated keypair for ``regenerate``, the device's own
        keypair for ``adopt_device_key``, or ``None`` when the key plan
        changes nothing.

    Raises:
        KeyMaterialError: If no fresh keypair with a usable derived id
            could be drawn.
        PlanConflictError: If the plan wants to adopt the device's key but
            the device reported no key material.
    """
    if change_plan.key_plan.regenerate:
        keypair: crypto_keys.KeyPair | None = fresh_node_keypair(taken)
    elif change_plan.key_plan.adopt_device_key:
        # plan_node_keypair only sets adopt_device_key once it has confirmed
        # both are present -- this guards the type, not a real code path.
        live_public = live.security.public_key
        live_private = live.security.private_key
        if live_public is None or live_private is None:  # pragma: no cover
            raise PlanConflictError(
                "Plan wants to adopt the device's key but the device reported none",
                field="security.public_key",
            )
        keypair = crypto_keys.KeyPair(private=live_private, public=live_public)
    else:
        keypair = None
    return keypair


def node_key_origin(key_plan: KeyPlan, *, pending_recovered: bool) -> KeyOrigin:
    """Decide a node's own keypair's origin for ``persist_result``/the admin alias.

    Args:
        key_plan: The plan's key decisions.
        pending_recovered: Whether this run recovered a pending key
            regeneration -- fed by
            :attr:`~meshprovision.provisioning.plan_types.PlanInputs.pending_keypair_recovered`
            via the plan (see :mod:`meshprovision.db.pending_keys`).

    Returns:
        :attr:`~meshprovision.db.schema.KeyOrigin.GENERATED` when this
        host minted the key (``key_plan.regenerate``) or this run
        recovered a pending regeneration; otherwise
        :attr:`~meshprovision.db.schema.KeyOrigin.CAPTURED` (the
        ``key_plan.adopt_device_key`` case -- the key was read from the
        device, never generated by this host).
    """
    if key_plan.regenerate or pending_recovered:
        return KeyOrigin.GENERATED
    return KeyOrigin.CAPTURED


def register_admin_alias(
    ctx: CliContext,
    db: DbSession,
    *,
    admin_ref: str,
    node_id: NodeId,
    keypair: crypto_keys.KeyPair | None,
    node_origin: KeyOrigin,
) -> None:
    """Additionally file a node's keys under an admin alias reference.

    Used by ``mesh admin bootstrap --ref <alias>``: whatever material was
    just written for the node itself (or, when the key plan changed
    nothing, whatever material the database already holds for it) is
    copied under ``admin_ref`` too, and any stale ``observed-*`` row
    holding the same material is collapsed onto it.

    The alias rows' origin follows the material's own provenance, not a
    fixed value: when ``keypair is not None``, the same material is also
    being written to the node's own ``<node_id>_pub``/``_priv`` rows this
    run (via ``persist_result``), so the alias gets that same
    ``node_origin`` -- labeling it GENERATED only when this run actually
    generated the key, never for adopted (#7449) or otherwise-captured
    material. When ``keypair is None``, the key plan changed nothing and
    the material comes from whatever the database already holds for the
    node -- so the alias copies the existing ``<node_id>_pub`` row's own
    recorded origin via :meth:`~meshprovision.db.keys.KeyRecord.with_origin`,
    rather than guessing or reusing ``node_origin`` (which was computed
    for a key plan that did not apply here).

    Args:
        ctx: The shared CLI context.
        db: The already-open database session.
        admin_ref: The alias reference to file the keys under.
        node_id: The node whose keys are being aliased.
        keypair: The keypair just applied to the device, or ``None`` when
            the key plan changed nothing (the database's existing rows
            are used instead).
        node_origin: The origin being recorded (or already recorded) for
            the node's own keypair this run -- see :func:`node_key_origin`.
    """
    now = datetime.now(tz=UTC)
    public_material: bytes | None
    private_material: SecretBytes | None
    alias_origin: KeyOrigin | None
    if keypair is not None:
        public_material = keypair.public
        private_material = keypair.private
        alias_origin = node_origin
    else:
        material = db.keys.keypair_for(node_id.hex)
        public_material = material.public
        private_material = material.private
        existing_public = db.keys.find(schema.ref_for(node_id.hex, KeyType.ADMIN_PUBLIC))
        alias_origin = existing_public.origin if existing_public is not None else None

    if public_material is None:
        ctx.warn(f"No public key material available to register alias {admin_ref!r}; skipping.")
    else:
        # from_material's origin kwarg is required and non-Optional (every
        # ordinary call site knows a concrete value up front); alias_origin
        # may legitimately be None (an unknown-provenance existing row), so
        # construct with a placeholder and immediately correct it via
        # with_origin, the one greppable place that propagates "unknown".
        public_record = KeyRecord.from_material(
            admin_ref,
            KeyType.ADMIN_PUBLIC,
            public_material,
            origin=alias_origin or KeyOrigin.CAPTURED,
            created_ts=now,
        ).with_origin(alias_origin)
        db.keys.upsert(public_record)
        if private_material is not None:
            private_record = KeyRecord.from_material(
                admin_ref,
                KeyType.ADMIN_PRIVATE,
                private_material,
                origin=alias_origin or KeyOrigin.CAPTURED,
                created_ts=now,
            ).with_origin(alias_origin)
            db.keys.upsert(private_record)
        # This alias's material may already sit on some other node's
        # row under a synthetic observed-* ref an earlier mesh adopt
        # minted before this alias existed -- collapse it now, same
        # as mesh admin import does.
        adopt_canonical_ref(db.nodes, db.keys, material=public_material, canonical_owner=admin_ref)


def capture_proven_private_key(
    db: DbSession,
    *,
    node_id: NodeId,
    live_private_key: SecretBytes | None,
    now: datetime,
) -> tuple[str, ...]:
    """Record a device-proven private key into the database (CC-D1 Option A).

    Completes the out-of-band admin-key-rotation flow (``mesh admin import
    --overwrite``, batches #27-#30): that command only ever writes the new
    ``<hex>_pub`` row, so nothing records the device's matching private key
    until this runs on a later ``mesh provision``. It is not admin-specific
    -- it applies to any node's own ``<hex>_pub``/``_priv`` pair, matching
    what ``mesh provision``/``mesh adopt`` already record for every other
    captured key.

    "Proves" means the live-reported private key derives the database's
    recorded public key (:func:`~meshprovision.crypto.keys.public_key_matches`)
    -- only a party that already holds the matching private key can satisfy
    this, and the public key itself was set by a prior, separately-trusted
    step (an out-of-band import, or an earlier ``persist_result`` write).

    Args:
        db: The already-open database session. Writes land in the
            in-memory session only; the caller must save.
        node_id: The node whose own ``<hex>_pub``/``_priv`` pair to check.
        live_private_key: The device's live-reported private key, or
            ``None`` when the device reported none.
        now: Timestamp to record on any row written.

    Returns:
        One operator-facing line per row written, in order; empty when
        nothing was written. The caller must save, and print the lines
        only once that save has succeeded -- they say the key is recorded.
    """
    if live_private_key is None:
        return ()
    pub_record = db.keys.find(schema.ref_for(node_id.hex, KeyType.ADMIN_PUBLIC))
    if pub_record is None:
        return ()
    try:
        pub_material = pub_record.material()
        proven = crypto_keys.public_key_matches(live_private_key, pub_material)
    except KeyMaterialError:
        # Nothing to capture, and nothing to warn about: the recorded
        # public key already passed field validation when the database
        # loaded, so only a live private key that is not 32 bytes gets
        # here -- and build_plan regenerates over such a key
        # ("missing_key_material"), so persist_result has just recorded
        # the new pair and this pre-apply private key is moot.
        return ()
    if not proven:
        return ()

    recorded: list[str] = []
    if not db.keys.has_private(node_id.hex):
        db.keys.upsert(
            KeyRecord.from_material(
                node_id.hex,
                KeyType.ADMIN_PRIVATE,
                live_private_key,
                origin=KeyOrigin.CAPTURED,
                created_ts=now,
            )
        )
        recorded.append(
            f"Recorded the device's private key for {node_id.display} "
            "(proof of possession of the recorded public key)."
        )

    # Also fill any OTHER existing reference (an admin alias) holding the
    # same proven public material whose own private row is missing or
    # stale -- but never create a new alias private row that didn't
    # already exist (CC-D1 Option A / CONSISTENCY-CHECK.md #5.2).
    for alias_pub in db.keys.of_type(KeyType.ADMIN_PUBLIC):
        alias_ref = alias_pub.owner_node_id
        if alias_ref == node_id.hex or db.keys.has_private(alias_ref):
            continue
        try:
            if alias_pub.material() != pub_material:
                continue
        except KeyMaterialError:
            continue
        if db.keys.find(schema.ref_for(alias_ref, KeyType.ADMIN_PRIVATE)) is None:
            continue
        db.keys.upsert(
            KeyRecord.from_material(
                alias_ref,
                KeyType.ADMIN_PRIVATE,
                live_private_key,
                origin=KeyOrigin.CAPTURED,
                created_ts=now,
            )
        )
        recorded.append(f"Filled the stale private key recorded for alias {alias_ref!r}.")

    return tuple(recorded)


def _reported_fingerprint(live: detect.LiveConfig) -> str:
    """Fingerprint the device's reported public key for a refusal hint.

    Args:
        live: The device's normalized live configuration.

    Returns:
        The key's fingerprint, or ``"<unknown>"`` when the device
        reported none.
    """
    live_public = live.security.public_key
    return fingerprint(live_public) if live_public is not None else "<unknown>"


def admin_key_mismatch_hint(
    node_hex: str,
    reported_key: bytes | None,
    public_keys: Mapping[str, bytes],
    *,
    rerun: str,
) -> str:
    """Build the hint for a refused #7449-style admin-node key change.

    Shared by ``mesh provision`` and ``mesh adopt``, whose refusals
    differ only in the command the operator re-runs afterwards.

    Only refs holding the node's *recorded* key ever go into the import
    command: a ref already holding the key the device *reports* is a clone
    or an impostor (two devices, one keypair), and importing over it would
    hand that device the other ref's authority, so that case gets no
    import command at all.

    Args:
        node_hex: The node's hex id.
        reported_key: The device's reported public key, or ``None``.
        public_keys: ``{key_ref: material}`` for every public key in the
            ``Keys`` sheet (:meth:`~meshprovision.db.keys.KeyRepository.
            public_key_map`).
        rerun: The command to re-run once the key is re-imported.

    Returns:
        The hint text. Its ``mesh admin import`` command overwrites the
        node's own ref and every alias holding the old key in one go
        (``--allow-alias`` when there is more than one), and it ends by
        naming the nodes to re-provision, so the lost key ends up
        authorized nowhere.
    """
    own_ref = schema.ref_for(node_hex, KeyType.ADMIN_PUBLIC)
    reported_fp = fingerprint(reported_key) if reported_key is not None else "<unknown>"
    recorded = public_keys.get(own_ref)
    old_refs = sorted(
        ref
        for ref, material in public_keys.items()
        if recorded is not None and material == recorded
    )
    conflicts = sorted(
        ref
        for ref, material in public_keys.items()
        if reported_key is not None and material == reported_key and ref not in old_refs
    )
    if conflicts:
        # Not "this admin node": the node may back no admin key at all, and
        # be refused only because the key it reports is another ref's.
        return (
            f"The connected device reports a different key (fingerprint {reported_fp}) than "
            f"the one recorded for {node_hex}. That key is already registered as "
            f"{', '.join(conflicts)}: a device "
            "holding another ref's keypair is a clone (CVE-2025-52464) or an impostor, not "
            "a key loss. Do not import it. Check which physical device this is, and see the "
            '"Duplicate (cloned) keys" section of docs/security.md.'
        )
    opening = (
        f"The connected device reports a different key (fingerprint {reported_fp}) than "
        "the one recorded for this admin node."
    )
    aliases = [ref for ref in old_refs if ref != own_ref]
    labels = [node_hex] + [
        ref.removesuffix("_pub") for ref in aliases if not observed_keys.is_observed_ref(ref)
    ]
    observed = [ref for ref in aliases if observed_keys.is_observed_ref(ref)]
    flags = "--overwrite --allow-alias" if len(labels) > 1 else "--overwrite"
    assignments = " ".join(f"{label}=<public key>" for label in labels)
    held_by = ", ".join(schema.ref_for(label, KeyType.ADMIN_PUBLIC) for label in labels)
    hint = (
        f"{opening} It is either a different device claiming its node id, or a genuine "
        "key loss (firmware #7449). Verify the physical device: the fingerprint is "
        "`sha256:` and the first 8 hex digits of `printf %s '<public key>' | base64 -d "
        "| sha256sum`, for the base64 public key the device itself shows. If it is "
        "genuine, register its key under every ref that holds the old one with "
        f"`mesh admin import {flags} {assignments}`, re-run `{rerun}` on this node, "
        f"then run `mesh provision` on every node that authorizes {held_by} (the import "
        "names them) so none of them keeps the lost key."
    )
    if observed:
        hint = (
            f"{hint} {', '.join(observed)} also holds the old key; `mesh admin import` "
            "cannot write an observed-* ref (see docs/security.md)."
        )
    return hint


_ADMIN_KEY_ROTATION_DOC_HINT: Final[str] = (
    "meshprovision has no in-tool way to rotate an admin node's key. See the \"Rotating an "
    "admin node's key\" section of docs/security.md for the out-of-band procedure."
)


def finalize_admin_key_rotation_error(
    exc: AdminKeyRotationRefusedError,
    live: detect.LiveConfig,
    *,
    pending_path: Path | None = None,
    public_keys: Mapping[str, bytes] = MappingProxyType({}),
) -> AdminKeyRotationRefusedError:
    """Attach the operator-facing hint to an admin-key-rotation refusal.

    :mod:`meshprovision.provisioning.plan` cannot import
    :mod:`meshprovision.crypto` (see its module docstring: "digests are
    the caller's job"), so it raises :class:`AdminKeyRotationRefusedError`
    with no hint at all. This is the one place that both catches the pure
    layer's refusal and has ``live`` (and a crypto import) in scope to
    compute the redacted fingerprint the operator needs to verify the
    device by hand -- never the raw base64 key.

    Args:
        exc: The refusal :func:`~meshprovision.provisioning.plan.build_plan`
            raised, with no hint set.
        live: The device's normalized live configuration, already read by
            the caller.
        pending_path: This node's pending-keypair sidecar path (see
            :mod:`meshprovision.db.pending_keys`), consulted for the
            ``"pending_key_recovered"`` reason -- a node that became
            admin-bearing between an interrupted run and its recovery.
        public_keys: Every public key in the ``Keys`` sheet, for the
            ``"adopt"`` reason's hint (see :func:`admin_key_mismatch_hint`).

    Returns:
        A new :class:`AdminKeyRotationRefusedError` carrying the same
        ``reason``/``admin_refs`` plus a filled-in ``hint`` and, for the
        ``"adopt"``/``"capture"``/:data:`~meshprovision.crypto.weakkeys.
        DUPLICATE_KEY_REASON` reasons, ``reported_fingerprint``.
    """
    if exc.reason == "adopt":
        reported_fingerprint = _reported_fingerprint(live)
        hint = admin_key_mismatch_hint(
            live.node_id.hex,
            live.security.public_key,
            public_keys,
            rerun="mesh provision",
        )
    elif exc.reason == DUPLICATE_KEY_REASON:
        # Checked by exact match, and before the generic CVE-2025-52464
        # branch below: DUPLICATE_KEY_REASON's own text also contains
        # that substring (it IS a CVE-2025-52464 finding), so the
        # substring check would otherwise mis-catch it and hand out the
        # wrong "upgrade firmware" hint for what is actually a cloned key.
        reported_fingerprint = _reported_fingerprint(live)
        hint = (
            f"The connected device's key (fingerprint {reported_fingerprint}) is shared "
            f"with another node already on file: {', '.join(exc.admin_refs)}. This is the "
            "CVE-2025-52464 vendor key-cloning failure mode -- compare the fingerprint "
            'with the one the device itself shows, and see the "Duplicate (cloned) keys" '
            "section of docs/security.md."
        )
    elif exc.reason == MESH_CLONE_KEY_REASON:
        # Exact match before the CVE substring branch, as for the
        # duplicate reason. Mesh evidence does not raise this refusal
        # itself (it is replayable); this keeps the hint right if it ever
        # reaches here.
        reported_fingerprint = _reported_fingerprint(live)
        hint = (
            f"The connected device's key (fingerprint {reported_fingerprint}) is advertised "
            "on the mesh by another node id at the same time or still on the air. Compare "
            "the fingerprint with the one the device itself shows and run `mesh network "
            "keys`: anyone can replay a public key, so mesh evidence alone does not prove "
            "the private key leaked. "
            'See the "Duplicate (cloned) keys" section of docs/security.md.'
        )
    elif exc.reason == "capture":
        reported_fingerprint = _reported_fingerprint(live)
        hint = (
            f"This node has no recorded key, and the key it reports (fingerprint "
            f"{reported_fingerprint}) is already registered as {', '.join(exc.admin_refs)}. "
            "If this device is that admin, re-run as `mesh admin bootstrap --ref <REF>` "
            "naming it. Otherwise two devices may share one keypair (CVE-2025-52464 key "
            "cloning) -- compare the fingerprint with the one the device itself shows, "
            "and see docs/security.md."
        )
    elif "CVE-2025-52464" in exc.reason:
        reported_fingerprint = None
        hint = (
            "Upgrade the node's firmware to >= 2.6.11 and re-run, or follow the rotation "
            'procedure in the "Rotating an admin node\'s key" section of docs/security.md.'
        )
    elif exc.reason == "alias":
        reported_fingerprint = None
        ref = exc.admin_refs[0].removesuffix("_pub") if exc.admin_refs else "<ref>"
        hint = (
            f"{ref!r} already names a different admin key. meshprovision does not re-point "
            f"an admin ref to a new device. Bootstrap this node under a new ref "
            f"(`--ref <NEW>`), add it to `admin_nodes`, and retire {ref!r} per "
            'docs/security.md -> "Rotating an admin node\'s key". Or, if '
            f"{ref!r} must name this device's key, verify it and use "
            "`mesh admin import --overwrite`."
        )
    elif exc.reason == "pending_key_recovered":
        # Edge case: this node became admin-bearing between an earlier
        # interrupted regenerate and this run's recovery of its pending
        # keypair. The device's key genuinely matches the pending file --
        # this is not a #7449/impostor situation -- but S1 still refuses,
        # since the key is about to be (re)recorded on an admin-bearing
        # node with no operator-verified out-of-band step.
        reported_fingerprint = None
        hint = (
            "The connected device's key matches a keypair saved locally by an earlier "
            f"interrupted `mesh provision` run (at {pending_path}), but this node now backs "
            f"authorized admin key(s): {', '.join(exc.admin_refs)}. It was not recorded. "
            f"{_ADMIN_KEY_ROTATION_DOC_HINT}"
        )
    else:
        reported_fingerprint = None
        hint = _ADMIN_KEY_ROTATION_DOC_HINT

    return AdminKeyRotationRefusedError(
        exc.message,
        reason=exc.reason,
        admin_refs=exc.admin_refs,
        reported_fingerprint=reported_fingerprint,
        hint=hint,
    )

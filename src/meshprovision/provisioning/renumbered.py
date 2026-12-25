"""Recognise, at connect time, a database node that firmware >= 2.8 renumbered.

Firmware 2.8 derives a node's id from its public key
(:func:`~meshprovision.nodeid.key_derived_id`): a node upgraded from 2.7
renumbers on its first 2.8 boot, and a 2.8 node after a key write. The
device then reports an id the database has no row for, and would look
FOREIGN. Two kinds of evidence say which row it was:

- the device's public key is exactly one live node row's recorded key
  (:func:`renumbered_row`), and the device's id is the one derived from it;
- the device holds, both halves, the pending keypair an interrupted
  ``mesh provision`` wrote to another id (:func:`renumbered_pending`), and
  its id is the one derived from that keypair.

``mesh provision`` and ``mesh adopt`` refuse such a node before writing
anything, naming the ``mesh db renumber`` command that moves the row
(:func:`renumbered_error`). They also refuse a device holding the key of
an archived row, or of a row a renumber moved while the device went back
to older firmware (:func:`key_held_elsewhere_error`). A pending keypair whose id has no live row
(an interrupted factory provisioning) is recovered under the new id
instead.

One renumber cannot be followed: firmware 2.8 creates a node's first key,
and so changes its id, the moment a LoRa region is first set, without a
reboot and in the middle of a run's writes (verified in firmware source;
what the rest of the run's admin messages then do is not).
:func:`region_first_refusal` refuses such a plan before anything is
written. Nothing here writes anything.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Final

from meshprovision.crypto.keys import public_key_matches
from meshprovision.db.pending_keys import find_pending_holding, load_pending
from meshprovision.db.schema import KeyType, is_canonical_node_owner
from meshprovision.device_id import same_hardware, trusted_device_id
from meshprovision.errors import NodeRenumberedError, PlanConflictError
from meshprovision.firmware import derives_node_id_from_key
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.provisioning.detect import is_factory_long_name, is_factory_short_name
from meshprovision.provisioning.plan_types import NameMatch

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.db.keys import KeyRepository
    from meshprovision.db.node_record import NodeRecord
    from meshprovision.db.nodes import NodeRepository
    from meshprovision.db.pending_keys import PendingKeypair
    from meshprovision.provisioning.detect_types import LiveConfig
    from meshprovision.provisioning.plan_types import ChangePlan

__all__ = [
    "PENDING_KEY_EVIDENCE",
    "SAME_KEY_EVIDENCE",
    "UNSET_REGION",
    "key_held_elsewhere_error",
    "left_behind_pending",
    "refuse_key_held_elsewhere",
    "refuse_renumbered",
    "refuse_renumbered_pending",
    "region_first_refusal",
    "renumber_command",
    "renumbered_by_hardware",
    "renumbered_error",
    "renumbered_pending",
    "renumbered_row",
    "same_name_rows",
]

SAME_KEY_EVIDENCE: Final[str] = "same public key"
"""Why a device is a row's node: it reports that row's recorded public key."""

PENDING_KEY_EVIDENCE: Final[str] = (
    "it holds the keypair an interrupted `mesh provision` wrote to it"
)
"""Why a device is a row's node: it holds that row's pending keypair."""


UNSET_REGION: Final[str] = "UNSET"
"""The LoRa region a factory-fresh device reports before one is set."""


def renumber_command(old: NodeId, new: NodeId) -> str:
    """Return the command that moves ``old``'s row to ``new``.

    Args:
        old: The id the database knows the node by.
        new: The id the device reports now.

    Returns:
        For example ``"mesh db renumber deadbe01 3a7c19e2"``.
    """
    return f"mesh db renumber {old.hex} {new.hex}"


def renumbered_error(
    old: NodeId, new: NodeId, *, evidence: str, name_both: bool = False
) -> NodeRenumberedError:
    """Build the refusal for a device that is ``old`` now reporting ``new``.

    Args:
        old: The id the database knows the node by.
        new: The id the device reports now.
        evidence: Why the device is ``old`` (:data:`SAME_KEY_EVIDENCE` or
            :data:`PENDING_KEY_EVIDENCE`).
        name_both: Whether the command must name ``new`` whatever the
            evidence (``mesh db renumber OLD`` would be refused).

    Returns:
        The error, its hint naming the command: ``mesh db renumber OLD`` for
        :data:`SAME_KEY_EVIDENCE`, also when the device_id agrees (the new id
        is derived from the recorded key), else :func:`renumber_command`.
    """
    # A matching device_id corroborates the key; a mismatching one (a possible
    # clone) keeps the explicit OLD NEW so the operator reads both ids.
    plain = not name_both and evidence in (
        SAME_KEY_EVIDENCE,
        f"{SAME_KEY_EVIDENCE} and device_id",
    )
    command = f"mesh db renumber {old.hex}" if plain else None
    return NodeRenumberedError(
        f"This is {old.display} ({evidence}) now reporting {new.display}: firmware >= 2.8 "
        "derives the node id from the key.",
        old=old.display,
        new=new.display,
        hint=(
            "Move its database row to the new id, then re-run: "
            f"`{command or renumber_command(old, new)}`"
        ),
    )


def renumbered_row(
    live: LiveConfig, *, nodes: NodeRepository, keys: KeyRepository
) -> NodeRecord | None:
    """Find the row a device reporting an unknown id was, by its public key.

    Args:
        live: The device's live configuration.
        nodes: The node repository.
        keys: The key repository.

    Returns:
        The one live (not archived) node row, other than the device's own
        id, whose recorded public key is exactly the device's, when the
        device's id is the one derived from that key; otherwise ``None``
        (no key, another id, no such row, or a key two node rows hold,
        which the duplicate-key audit reports instead).
    """
    public = live.security.real_public_key
    if public is None or key_derived_id(public) != live.node_id:
        return None
    record = _key_holder_row(live, public, nodes=nodes, keys=keys)
    if record is None or record.is_archived:
        return None
    return record


def _key_holder_row(
    live: LiveConfig, public: bytes, *, nodes: NodeRepository, keys: KeyRepository
) -> NodeRecord | None:
    """Return the one node row, other than the device's own id, recording ``public``.

    Archived rows count; ``None`` when no node row or two or more hold the
    key, or the one key row's node has no row at all.
    """
    holders = [
        record.owner_node_id
        for record in keys.of_type(KeyType.ADMIN_PUBLIC)
        if is_canonical_node_owner(record.owner_node_id)
        and record.owner_node_id != live.node_id.hex
        and record.material() == public
    ]
    return nodes.find(holders[0]) if len(holders) == 1 else None


def key_held_elsewhere_error(
    live: LiveConfig, *, nodes: NodeRepository, keys: KeyRepository
) -> NodeRenumberedError | None:
    """Explain a device whose public key another row holds but :func:`renumbered_row` cannot tie.

    Two cases are told apart, both for a device whose id has no row:

    - the one node row recording the key is archived (``mesh db forget``):
      the device is that node back in service, or a clone of its key;
    - that row is live under the id firmware >= 2.8 derives from the key
      (a ``mesh db renumber`` moved it there), while the device reports
      another id: it is that node on firmware < 2.8, or a clone.

    Any other key match is left to the duplicate-key and clone audits.

    Args:
        live: The device's live configuration.
        nodes: The node repository.
        keys: The key repository.

    Returns:
        The refusal, or ``None`` when neither case applies.
    """
    public = live.security.real_public_key
    if public is None:
        return None
    record = _key_holder_row(live, public, nodes=nodes, keys=keys)
    if record is None:
        return None
    held, new, derived = record.node, live.node_id, key_derived_id(public)
    if record.is_archived:
        # Derived from the recorded key: OLD alone names it; else NEW and --force.
        command = (
            f"mesh db renumber {held.hex}"
            if derived == new
            else f"{renumber_command(held, new)} --force"
        )
        return NodeRenumberedError(
            f"This device, reporting {new.display}, has the public key recorded for "
            f"{held.display}, whose row was archived via `mesh db forget`: it is that node, "
            "or a clone of its key (CVE-2025-52464).",
            old=held.display,
            new=new.display,
            hint=(
                f"If it is {held.display} back in service, clear the archived_at cell of its "
                f"row in the Nodes sheet by hand, then run `{command}` and re-run."
            ),
        )
    if derived == held and derived != new:
        return NodeRenumberedError(
            f"This device, reporting {new.display}, has the public key recorded for "
            f"{held.display}, the id firmware >= 2.8 derives from that key: it is "
            f"{held.display} on firmware < 2.8, or a clone of its key (CVE-2025-52464).",
            old=held.display,
            new=new.display,
            hint=(
                f"If it is {held.display}, upgrade it to firmware >= 2.8, or move its row "
                f"back: `{renumber_command(held, new)} --force`."
            ),
        )
    return None


def refuse_key_held_elsewhere(
    live: LiveConfig, *, nodes: NodeRepository, keys: KeyRepository
) -> None:
    """Refuse a device another row's key ties to it (see :func:`key_held_elsewhere_error`).

    Call only when the device's id has no row of its own.

    Args:
        live: The device's live configuration.
        nodes: The node repository.
        keys: The key repository.

    Raises:
        NodeRenumberedError: If the device is one.
    """
    error = key_held_elsewhere_error(live, nodes=nodes, keys=keys)
    if error is not None:
        raise error


def same_name_rows(live: LiveConfig, *, nodes: NodeRepository) -> tuple[NameMatch, ...]:
    """Find the active rows that have a device's live short or long name.

    For a device whose id has no row, to say which node it may be when
    :func:`renumbered_row` cannot tell: one that lost its key comes back
    under a new id with a new key, so only its names still match. Names
    are compared by ``casefold()``, as name allocation does; archived rows
    are skipped (their names are free) and a factory-default name is
    never compared (every unnamed device has one).

    Args:
        live: The device's live configuration.
        nodes: The node repository.

    Returns:
        One :class:`~meshprovision.provisioning.plan_types.NameMatch` per
        matching row, in the ``Nodes`` sheet's order.
    """
    short = "" if is_factory_short_name(live.short_name, live.node_id) else live.short_name
    long = "" if is_factory_long_name(live.long_name, live.node_id) else live.long_name
    matches = []
    for record in nodes.all():
        if record.is_archived or record.node_id == live.node_id.hex:
            continue
        fields = tuple(
            field
            for field, live_name, row_name in (
                ("short_name", short, record.short_name),
                ("long_name", long, record.long_name),
            )
            if live_name and live_name.casefold() == row_name.casefold()
        )
        if fields:
            matches.append(NameMatch(node=record.node, fields=fields))
    return tuple(matches)


def renumbered_by_hardware(live: LiveConfig, *, nodes: NodeRepository) -> NodeRecord | None:
    """Find the row a device reporting an unknown id was, by its hardware id.

    For a node whose key changed (lost, or rewritten elsewhere), so that
    :func:`renumbered_row` cannot tie it: ``MyNodeInfo.device_id`` comes
    from the silicon and survives the renumber (see
    :mod:`meshprovision.device_id`).

    Args:
        live: The device's live configuration.
        nodes: The node repository.

    Returns:
        The one live (not archived) row, other than the device's own id,
        that recorded the device's ``device_id``; ``None`` when the device
        reports none, is a native node (see
        :func:`~meshprovision.device_id.trusted_device_id`), or no row or two
        or more rows recorded it.
    """
    if not trusted_device_id(live.device_id, live.hw_model):
        return None
    rows = [
        record
        for record in nodes.all()
        if not record.is_archived
        and record.node_id != live.node_id.hex
        and same_hardware(record.device_id, live.device_id)
    ]
    return rows[0] if len(rows) == 1 else None


def _hardware_renumbered_error(record: NodeRecord, live: LiveConfig) -> NodeRenumberedError:
    """Build the refusal for a device whose hardware id is ``record``'s, under another id."""
    old, new = record.node, live.node_id
    return NodeRenumberedError(
        f"This is the hardware recorded for {old.display} (same device_id {live.device_id}) "
        f"now reporting {new.display}, with another key: a node whose key changed comes back "
        "under a new id once it runs firmware >= 2.8, which derives the node id from the key.",
        old=old.display,
        new=new.display,
        hint=(
            f"If it is still {old.display}, move its row: `{renumber_command(old, new)} "
            "--force` (the key no longer proves it), then re-run. If this board now serves "
            f"as another node, clear the device_id cell of {old.display}'s row in the Nodes "
            "sheet first."
        ),
    )


def refuse_renumbered(
    live: LiveConfig, *, nodes: NodeRepository, keys: KeyRepository, db_path: Path
) -> PendingKeypair | None:
    """Refuse a device that is a renumbered database node.

    By its public key (:func:`renumbered_row`), else by the pending keypair
    of a live row it holds (:func:`refuse_renumbered_pending`), else by its
    hardware id (:func:`renumbered_by_hardware`). A key match whose recorded
    hardware id differs from the device's still refuses, saying so: it may
    be a clone of the key on other hardware. The pending keypair comes
    before the hardware id: an interrupted key write leaves the row's
    device_id matching too, and only the pending story says the key is
    proven (``mesh db renumber`` without ``--force``).

    Call only when the device's id has no row of its own.

    Args:
        live: The device's live configuration.
        nodes: The node repository.
        keys: The key repository.
        db_path: The database's path (the pending keypairs sit beside it).

    Returns:
        The pending keypair to recover under the device's id, as
        :func:`refuse_renumbered_pending` finds it, so a caller need not
        search the pending files again; ``None`` when there is none.

    Raises:
        NodeRenumberedError: If the device is one.
    """
    record = renumbered_row(live, nodes=nodes, keys=keys)
    if record is not None:
        hardware = same_hardware(record.device_id, trusted_device_id(live.device_id, live.hw_model))
        if hardware is True:
            evidence = f"{SAME_KEY_EVIDENCE} and device_id"
        elif hardware is False:
            evidence = (
                f"{SAME_KEY_EVIDENCE}, but device_id {live.device_id}, not the recorded "
                f"{record.device_id}: if it is not the same board, it is a clone of the key "
                "(CVE-2025-52464), and the row must not move"
            )
        else:
            evidence = SAME_KEY_EVIDENCE
        raise renumbered_error(
            record.node,
            live.node_id,
            evidence=evidence,
            name_both=_pending_disagrees(db_path, record.node, live.node_id),
        )
    recovered = refuse_renumbered_pending(live, db_path=db_path, nodes=nodes)
    by_hardware = renumbered_by_hardware(live, nodes=nodes)
    if by_hardware is not None:
        raise _hardware_renumbered_error(by_hardware, live)
    return recovered


def _pending_disagrees(db_path: Path, old: NodeId, new: NodeId) -> bool:
    """Tell whether ``old``'s pending keypair derives another id than ``new``.

    ``mesh db renumber OLD`` then refuses to choose between the recorded
    key and the pending one; naming ``new`` moves the row.
    """
    pending = load_pending(db_path, old, log_level=logging.DEBUG)
    return pending is not None and key_derived_id(pending.public) != new


def renumbered_pending(
    live: LiveConfig, pending: PendingKeypair | None, *, nodes: NodeRepository
) -> PendingKeypair | None:
    """Decide what a pending keypair the device holds, filed under another id, means.

    Args:
        live: The device's live configuration.
        pending: The pending keypair the device holds exactly, found by
            :func:`~meshprovision.db.pending_keys.find_pending_holding`,
            or ``None``.
        nodes: The node repository.

    Returns:
        ``pending``, to recover under the device's id, when the device's
        id derives from it and its own id has no row (an interrupted
        factory provisioning, or a row already moved); ``None`` when
        there is none, the id does not derive from it, or its id's row is
        archived.

    Raises:
        NodeRenumberedError: If its id has a live row: that row must be
            moved first (``mesh db renumber`` accepts the pending keypair
            as proof).
    """
    if pending is None or key_derived_id(pending.public) != live.node_id:
        return None
    record = nodes.find(pending.node_id)
    if record is None:
        return pending
    if record.is_archived:
        return None
    raise renumbered_error(pending.node_id, live.node_id, evidence=PENDING_KEY_EVIDENCE)


def left_behind_pending(
    live: LiveConfig, pending: PendingKeypair | None, *, nodes: NodeRepository
) -> PendingKeypair | None:
    """Find a pending keypair ``mesh db renumber`` moved the row for, but not the file.

    For a device whose id already has a row: the file is still filed under
    the id the row had, which now has no row. ``pending`` must come from
    :func:`~meshprovision.db.pending_keys.find_pending_holding`, so the
    device holds both of its halves.

    Args:
        live: The device's live configuration.
        pending: The pending keypair the device holds exactly, or ``None``.
        nodes: The node repository.

    Returns:
        ``pending`` when the device's id derives from it and the id it is
        filed under has no row (live or archived); else ``None``.
    """
    if pending is None or key_derived_id(pending.public) != live.node_id:
        return None
    return pending if nodes.find(pending.node_id) is None else None


def region_first_refusal(plan: ChangePlan, live: LiveConfig) -> PlanConflictError | None:
    """Refuse a plan that sets a firmware 2.8 device's LoRa region for the first time.

    Firmware 2.8 holds back key generation while the region is unset and
    creates the key, renumbering the node, as soon as one is first set
    (``AdminModule`` -> ``ensurePkiIdentity``): the rest of this run's
    writes would go to an id the device no longer has. An empty or
    unparseable firmware version is treated as older firmware. A device
    that already holds a key and the id derived from it keeps both (see
    :func:`_keeps_its_id`), and is not refused.

    Args:
        plan: The plan about to be applied.
        live: The device's live configuration the plan was built from.

    Returns:
        The refusal when the plan writes ``lora.region``, the device
        reports :data:`UNSET_REGION`, its firmware is >= 2.8 and it would
        not keep its id; else ``None``.
    """
    lora = plan.section("lora")
    change = next((c for c in lora.changes if c.field == "region"), None) if lora else None
    if (
        change is None
        or str(live.value("lora", "region")) != UNSET_REGION
        or not derives_node_id_from_key(live.firmware_version)
        or _keeps_its_id(plan, live)
    ):
        return None
    return PlanConflictError(
        f"{live.node_id.display} has no LoRa region yet, and firmware >= 2.8 creates its key "
        "and changes its node id the moment a region is first set: the rest of this run's "
        "writes would go to an id the device no longer has.",
        field="lora.region",
        hint=(
            "Set the LoRa region first (Meshtastic app, or "
            f"`meshtastic --set lora.region {change.desired}`), reconnect, then run "
            "`mesh provision` again."
        ),
    )


def _keeps_its_id(plan: ChangePlan, live: LiveConfig) -> bool:
    """Tell whether a first region leaves a firmware 2.8 device's key, and so its id, alone.

    An unlicensed device holding a private key only re-derives its public
    key from it when the region is first set (``CryptoEngine::ensurePkiKeys``)
    and keeps its id when that is already the key's derived one
    (``NodeDB::createNewIdentity``); both verified in the firmware source
    at 2.8.0, 2.8.1 and 2.8.2. A licensed device takes another path and is never
    trusted to, nor is a plan that writes a new key in the same run.
    """
    public, private = live.security.real_public_key, live.security.real_private_key
    return (
        not live.is_licensed
        and not plan.key_plan.regenerate
        and public is not None
        and private is not None
        and key_derived_id(public) == live.node_id
        and public_key_matches(private, public)
    )


def refuse_renumbered_pending(
    live: LiveConfig, *, db_path: Path, nodes: NodeRepository
) -> PendingKeypair | None:
    """Refuse a device that holds the pending keypair of a live row and reports its derived id.

    Part of :func:`refuse_renumbered`, for ``mesh provision`` and ``mesh adopt``
    alike: a device an interrupted ``mesh provision`` renumbered is that row's
    node, and treating it as a new one would record one device under two rows.
    Call only when the device's id has no row of its own.

    Args:
        live: The device's live configuration.
        db_path: The database's path (the pending keypairs sit beside it).
        nodes: The node repository.

    Returns:
        The pending keypair to recover under the device's id (see
        :func:`renumbered_pending`), or ``None``. ``mesh provision`` recovers
        it; ``mesh adopt`` never recovers a pending keypair.

    Raises:
        NodeRenumberedError: If the device is one (see :func:`renumbered_pending`).
    """
    public, private = live.security.real_public_key, live.security.real_private_key
    if public is None or private is None:
        return None
    return renumbered_pending(
        live, find_pending_holding(db_path, public=public, private=private), nodes=nodes
    )

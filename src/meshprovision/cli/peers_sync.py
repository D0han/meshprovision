"""Run the peers sync against one open device session, for ``mesh peers`` and ``mesh provision``.

Reads the connected device's NodeDB and the database's fleet, plans which
contacts and favorites are missing (:mod:`meshprovision.provisioning.peers`),
and, when asked, writes them and reads the result back. It never writes the
database: peers are derived from it, not recorded in it.

Split from :mod:`meshprovision.cli.peers` (the ``mesh peers`` command) so
:mod:`meshprovision.cli.provision` can run the same step without importing
another command module.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from meshprovision.config.fleets import fleets_path
from meshprovision.errors import (
    ConnectionBackendError,
    ExitCode,
    MeshprovisionError,
    PlanConflictError,
)
from meshprovision.nodeid import NodeId
from meshprovision.provisioning import connection, detect, peers
from meshprovision.provisioning.device_write import DEVICE_EXCEPTIONS

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext, DbSession
    from meshprovision.config.fleets import Fleets
    from meshprovision.provisioning.apply import DeviceSession

__all__ = [
    "PeersReport",
    "run_peers",
    "sync_peers_after_provision",
]


@dataclass(frozen=True, slots=True)
class PeersReport:
    """The result of one peers run.

    Attributes:
        own_node: The connected device's id.
        plan: What was missing when the run started.
        applied: Whether writes were attempted (``--apply``).
        outcome: What the device accepted, or ``None`` for a dry run or an
            empty plan.
        remaining: Nodes still missing contact or favorite (or, with
            ``--prune-archived``, still favorited although archived) after
            the read-back; always empty for a dry run.
    """

    own_node: NodeId
    plan: peers.PeersPlan
    applied: bool
    outcome: peers.PeersOutcome | None = None
    remaining: tuple[NodeId, ...] = ()

    @property
    def exit_code(self) -> int:
        """The process exit code for this run.

        Returns:
            ``OK`` unless a write raised or did not survive the read-back,
            then ``PROVISIONING``. A dry run with work pending is ``OK``:
            it only reports.
        """
        failed = self.outcome is not None and not self.outcome.ok
        return int(ExitCode.PROVISIONING if failed or self.remaining else ExitCode.OK)


def _weak_key_warning(contact: peers.PeerContact) -> str:
    """Word the warning for a contact the weak-key screen refused.

    Args:
        contact: A contact whose ``weak_reason`` is set.

    Returns:
        The warning text after the node's id: what failed, what was not
        written, and what to do about it.
    """
    if contact.public_key is not None:
        return (
            f"its recorded public key failed the weak-key audit ({contact.weak_reason}); "
            "not added or favorited. Run `mesh db verify`, then re-key the node "
            "(`mesh provision --force-regenerate-key`)."
        )
    return (
        "the database records no public key and the key the device holds failed the "
        f"weak-key audit ({contact.weak_reason}); not favorited. Record the node's real "
        "key (`mesh adopt` on that node), or remove the entry from the device."
    )


def _plan(
    db: DbSession,
    session: DeviceSession,
    *,
    known_bad: frozenset[bytes],
    prune_archived: bool,
    left_out: frozenset[str],
) -> tuple[NodeId, peers.PeersPlan, dict[NodeId, str]]:
    """Plan the sync against the session's current interface.

    Args:
        db: The open database session.
        session: The open device session.
        known_bad: The known-bad-keys blocklist for the weak-key audit.
        prune_archived: Whether to plan unfavoriting archived nodes.
        left_out: The fleets whose nodes are not sent.

    Returns:
        The device's own id, the plan, and the warning for each
        weak-keyed node (``{node: message}``, from :func:`_weak_key_warning`).
    """
    iface = session.interface
    own = detect.read_node_id(iface)
    nodes = db.nodes.all()
    public_keys = peers.public_key_map(db.keys, nodes)
    live = peers.read_live_peers(iface)
    contacts = peers.screen_held_keys(
        peers.screen_contacts(
            peers.build_contacts(nodes, public_keys, left_out=left_out),
            public_keys,
            known_bad=known_bad,
        ),
        live,
        public_keys,
        known_bad=known_bad,
    )
    reasons = {c.node_id: _weak_key_warning(c) for c in contacts if c.weak_reason}
    archived = peers.archived_node_ids(nodes) if prune_archived else ()
    plan = peers.plan_peers(own, contacts, live, archived=archived)
    return own, plan, reasons


@dataclass(frozen=True, slots=True)
class _ReadBack:
    """What the device showed after the writes and a reconnect.

    Attributes:
        node_id: The id of the device that answered, or ``None`` when the
            session cannot read back.
        missing: Nodes it still lacks as contact or favorite.
        still_favorited: Archived nodes it still has favorited.
    """

    node_id: NodeId | None = None
    missing: tuple[NodeId, ...] = ()
    still_favorited: tuple[NodeId, ...] = ()


def _remaining_after(
    db: DbSession,
    session: DeviceSession,
    *,
    known_bad: frozenset[bytes],
    prune_archived: bool,
    left_out: frozenset[str],
) -> _ReadBack:
    """Re-read the device after the writes and list what did not stick.

    Args:
        db: The open database session.
        session: The open device session.
        known_bad: The blocklist the first plan was screened with.
        prune_archived: Whether the first plan unfavorited archived nodes.
        left_out: The fleets whose nodes were not sent.

    Returns:
        The read-back, with the id of the device that answered; empty when
        the session cannot read back (an in-place session has no
        independent view of the device).
    """
    if not session.reads_back:
        return _ReadBack()
    session.refresh()
    got, replan, _ = _plan(
        db, session, known_bad=known_bad, prune_archived=prune_archived, left_out=left_out
    )
    return _ReadBack(
        node_id=got,
        missing=tuple(action.contact.node_id for action in replan.actions),
        still_favorited=replan.unfavorite,
    )


def _planned_nodes(plan: peers.PeersPlan) -> tuple[NodeId, ...]:
    """List every node the plan changes, for a read-back that cannot confirm any.

    Args:
        plan: The plan that was applied.

    Returns:
        The nodes to add or favorite, then the archived nodes to unfavorite.
    """
    return (*(action.contact.node_id for action in plan.actions), *plan.unfavorite)


def _refuse_own_fleet(db: DbSession, own: NodeId, fleets: Fleets | None, *, expected: Path) -> None:
    """Refuse to write to a device whose own fleet is only observed, or defined nowhere.

    Args:
        db: The open database session.
        own: The connected device's id.
        fleets: The fleets file, or ``None`` when there is none.
        expected: Where the fleets file is looked for.

    Raises:
        PlanConflictError: If its row is in a ``manage: false`` fleet, or in
            one that no fleets file defines.
    """
    record = db.nodes.find(own)
    if record is None or not record.fleet:
        return
    if fleets is None or record.fleet not in fleets.rules:
        why = (
            f"but there is no {expected} to say what that is"
            if fleets is None
            else f"which {expected} does not define"
        )
        raise PlanConflictError(
            f"The connected device, {own.display}, is in fleet {record.fleet!r}, {why}, so "
            "nothing is written to it.",
            field="fleet",
            hint="Run it without --apply to only see the report, define the fleet in that file "
            "(or check --template-path), or take the node out of it with "
            f"`mesh fleet set {own.hex} --no-fleet`.",
        )
    if record.fleet not in fleets.unmanaged:
        return
    raise PlanConflictError(
        f"Fleet {record.fleet!r} has manage: false in {fleets.path}, so nothing is written to "
        f"its node {own.display}, the connected device.",
        field="fleet",
        hint="Run it without --apply to only see the report, or move the node with "
        "`mesh fleet set`.",
    )


def run_peers(
    ctx: CliContext,
    db: DbSession,
    session: DeviceSession,
    *,
    apply: bool,
    prune_archived: bool = False,
    fleets: Fleets | None = None,
) -> PeersReport:
    """Plan the peers sync and, with ``apply``, perform and verify it.

    Args:
        ctx: The shared CLI context, used for progress output.
        db: The open database session (read only here).
        session: The open device session.
        apply: Whether to write. ``False`` only reports the plan.
        prune_archived: Whether to also unfavorite nodes archived in the
            database that the device still has favorited.
        fleets: The fleets file, or ``None`` when there is none. The nodes
            of its ``manage: false`` fleets, and of a fleet it does not
            define, are not sent; what the device already holds of them,
            a favorite included, stays.

    Returns:
        The report. Every problem that needs attention is also printed
        through ``ctx``. When the device cannot be reconnected to after
        the writes, every planned node is reported unconfirmed (the count
        of changes sent leaves out the writes that failed).

    Raises:
        PlanConflictError: With ``apply``, if the device itself is in a
            ``manage: false`` fleet. Raised before anything is written.
    """
    known_bad = ctx.known_bad_keys()
    observed = frozenset() if fleets is None else fleets.unmanaged
    defined = frozenset() if fleets is None else frozenset(fleets.rules)
    in_fleets = [record for record in db.nodes.all() if record.fleet and not record.is_archived]
    left_out = observed | {record.fleet for record in in_fleets if record.fleet not in defined}
    own, plan, weak_reasons = _plan(
        db, session, known_bad=known_bad, prune_archived=prune_archived, left_out=left_out
    )
    if apply:
        _refuse_own_fleet(db, own, fleets, expected=fleets_path(ctx.settings.template_path))
    others = [record for record in in_fleets if record.node != own]
    not_sent = [record.node.display for record in others if record.fleet in observed]
    if not_sent:
        ctx.info(f"Not sent, of a fleet with manage: false: {', '.join(not_sent)}")
    undefined = [record.node.display for record in others if record.fleet not in defined]
    if undefined:
        ctx.warn(
            f"Not sent, of a fleet not defined in {fleets_path(ctx.settings.template_path)}: "
            f"{', '.join(undefined)}. Define the fleet there, or change the node's with "
            "`mesh fleet set`."
        )
    for node_id in plan.weak_key:
        ctx.warn(f"{node_id.display}: {weak_reasons[node_id]}")
    for node_id in plan.key_mismatch:
        ctx.warn(
            f"{node_id.display}: the device holds a different public key than the database; "
            "left alone. Verify which is right (`mesh adopt` re-reads the device). If that "
            "node got a new key on firmware < 2.8, this device keeps the old one; the expected "
            f"remedy (untested) is `meshtastic --remove-node '{node_id.display}'` here, then "
            "`mesh peers` again."
        )
    if plan.no_key:
        names = ", ".join(node_id.display for node_id in plan.no_key)
        ctx.warn(f"No public key recorded for {names}: they cannot be added as contacts.")
    for action in plan.actions:
        steps = [
            s
            for s, on in (("add contact", action.add_contact), ("favorite", action.favorite))
            if on
        ]
        ctx.info(f"{action.contact.node_id.display}: {' + '.join(steps)}")
    for node_id in plan.unfavorite:
        ctx.info(f"{node_id.display}: archived in the database; unfavorite")
    if plan.is_empty:
        attention = len(plan.weak_key) + len(plan.key_mismatch) + len(plan.no_key)
        if attention:
            ctx.info(f"Nothing to write; {attention} node(s) left as reported above.")
        else:
            ctx.success("Peers are in sync: nothing to change.")
        return PeersReport(own_node=own, plan=plan, applied=apply)
    if not apply:
        changes = len(plan.actions) + len(plan.unfavorite)
        ctx.info(f"{changes} node(s) need changes; re-run with --apply to write them.")
        return PeersReport(own_node=own, plan=plan, applied=False)

    outcome = peers.apply_peers(session.interface.localNode, plan)
    for node_id, message in outcome.failures:
        ctx.error(f"{node_id.display}: {message}")
    try:
        read_back = _remaining_after(
            db, session, known_bad=known_bad, prune_archived=prune_archived, left_out=left_out
        )
    except ConnectionBackendError as exc:
        unconfirmed = _planned_nodes(plan)
        failed = {node_id for node_id, _ in outcome.failures}
        sent = sum(1 for node_id in unconfirmed if node_id not in failed)
        ctx.error(
            f"Sent {sent} node change(s), but could not reconnect to confirm them ({exc}). "
            "Re-run `mesh peers` to check."
        )
        return PeersReport(
            own_node=own, plan=plan, applied=True, outcome=outcome, remaining=unconfirmed
        )
    if read_back.node_id is not None and read_back.node_id != own:
        # Never judge the writes by another device's NodeDB: it says nothing
        # about whether the one written to took them.
        ctx.error(
            f"Reconnected to a different node ({read_back.node_id.display}) than the one "
            f"written to ({own.display}); could not confirm the changes. Re-run `mesh peers` "
            "with the right device connected to check."
        )
        return PeersReport(
            own_node=own, plan=plan, applied=True, outcome=outcome, remaining=_planned_nodes(plan)
        )
    missing, still_favorited = read_back.missing, read_back.still_favorited
    if missing:
        names = ", ".join(node_id.display for node_id in missing)
        ctx.error(f"Sent, but the device does not show {names} after reconnecting.")
    if still_favorited:
        names = ", ".join(node_id.display for node_id in still_favorited)
        ctx.error(f"Sent, but the device still has {names} favorited after reconnecting.")
    remaining = (*missing, *still_favorited)
    if not remaining and outcome.ok:
        pruned = f", {len(plan.unfavorite)} archived node(s) unfavorited" if plan.unfavorite else ""
        ctx.success(f"Peers synced: {len(plan.actions)} node(s) updated{pruned}.")
    return PeersReport(own_node=own, plan=plan, applied=True, outcome=outcome, remaining=remaining)


def sync_peers_after_provision(
    ctx: CliContext, db: DbSession, session: DeviceSession, *, fleets: Fleets | None = None
) -> None:
    """Run the sync as the optional last step of ``mesh provision``.

    Never fatal: the node is already provisioned and recorded, so any
    failure here is a warning to re-run ``mesh peers --apply``.

    Args:
        ctx: The shared CLI context.
        db: The open database session.
        session: The open device session, already past its provisioning
            reconnect.
        fleets: The fleets file, or ``None`` when there is none.
    """
    ctx.info("Syncing peer contacts and favorites (template: sync_peers)...")
    caught: tuple[type[BaseException], ...] = (
        MeshprovisionError,
        *DEVICE_EXCEPTIONS,
        *connection.device_io_errors(),
    )
    try:
        report = run_peers(ctx, db, session, apply=True, fleets=fleets)
    except caught as exc:
        ctx.warn(
            f"Peer sync failed ({exc}); the node itself is provisioned. Run `mesh peers --apply`."
        )
        return
    if report.exit_code:
        ctx.warn("Peer sync incomplete; run `mesh peers --apply` to retry.")

"""``mesh db renumber``: move a node's database row to the id firmware 2.8 gave it.

Firmware >= 2.8 derives a node's id from its public key, so a node upgraded
from 2.7, or one whose key changed, comes back under a new id. This command
moves everything the database keys by node id (see
:mod:`meshprovision.db.renumber`), then the pending-keypair file, the
lorastats region memo entry and the ``mesh health`` history
(:mod:`meshprovision.cli.renumber_follow`). Without arguments it only lists the rows the
stored ``mesh network`` key data shows renumbered
(:mod:`meshprovision.cli.db_renumber_list`). Offline: no device, no
network. Registered on the ``mesh db`` group by
:mod:`meshprovision.cli.db_cmd`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    new_node_id_callback,
    node_id_callback,
    pass_cli,
)
from meshprovision.cli.db_discard import discard_extra_content_option, discarded_json
from meshprovision.cli.db_renumber_list import list_candidates
from meshprovision.cli.help_format import MeshCommand
from meshprovision.cli.renumber_follow import follow_renumber
from meshprovision.db import pending_keys
from meshprovision.db.renumber import (
    DerivedId,
    Renumbered,
    check_renumber,
    derive_new_id,
    is_derived_id,
    renumber_rows,
)
from meshprovision.db.schema import KeyType, ref_for
from meshprovision.errors import AtomicWriteError
from meshprovision.health.store import HistoryMove

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.nodeid import NodeId

__all__ = ["db_renumber"]


def _move_pending(ctx: CliContext, db_path: Path, old: NodeId, new: NodeId) -> Path | None:
    """Move ``old``'s pending keypair to ``new`` after the save, warning (not failing) on error."""
    try:
        return pending_keys.move_pending(db_path, old, new)
    except AtomicWriteError as exc:
        ctx.warn(
            f"The pending keypair of {old.display} could not be moved to {new.display} ({exc}); "
            f"it stays at {pending_keys.pending_key_path(db_path, old)}. The next "
            f"`mesh provision` of {new.display} recovers it from there when the device holds it."
        )
        return None


def _question(old: NodeId, new: NodeId, derived: DerivedId | None) -> str:
    """Ask to move ``old`` to ``new``, naming the evidence when ``new`` was derived."""
    evidence = (
        ""
        if derived is None
        else (
            f" {new.display} is the id firmware 2.8 derives from {old.display}'s "
            f"{derived.source.label}."
        )
    )
    return (
        f"Move {old.display}'s row, keys and key references to {new.display}?{evidence} "
        "Do this only for the same device, now reporting the new id."
    )


def _admin_nodes_hint(ctx: CliContext, moved: Renumbered) -> bool | None:
    """Say whether the template's ``admin_nodes`` names the old id, which now names no key.

    The template is read, never edited. When it does not load (or there
    is none), the hint is the general one, given whenever the node's
    public key moved.

    Returns:
        Whether ``admin_nodes`` names the old id; ``None`` when the
        template was not read.
    """
    old, new = moved.old, moved.new
    template = ctx.read_template_quietly()
    if template is None:
        if moved.referencing or ref_for(new.hex, KeyType.ADMIN_PUBLIC) in moved.keys:
            ctx.info(f"If your template's admin_nodes names {old.hex}, change it to {new.hex}.")
        return None
    if old.hex not in template.admin_nodes:
        return False
    ctx.warn(
        f"Template {ctx.settings.template_path} names {old.hex} in admin_nodes: "
        f"change it to {new.hex}."
    )
    return True


@click.command(name="renumber", cls=MeshCommand, context_settings=CONTEXT_SETTINGS)
@click.argument("old", required=False, callback=node_id_callback)
@click.argument("new", required=False, callback=new_node_id_callback)
@click.option(
    "--force",
    is_flag=True,
    default=False,
    help="Move the row even when NEW is not the id derived from a key OLD is known to hold.",
)
@click.option("-y", "--yes", is_flag=True, default=False, help="Assume yes to the confirmation.")
@discard_extra_content_option
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@pass_cli
@handle_cli_errors
def db_renumber(
    ctx: CliContext,
    *,
    old: NodeId | None,
    new: NodeId | None,
    force: bool,
    yes: bool,
    discard_extra_content: bool,
    json_output: bool,
) -> None:
    """List firmware 2.8 renumbers, or move OLD to NEW (NEW optional).

    With OLD: move the node's row, keys and key references to NEW. NEW
    must be the id firmware >= 2.8 derives from OLD's recorded public key
    (or from the pending keypair an interrupted ``mesh provision`` left),
    unless ``--force``. Without NEW, that derived id is used. The row gets
    a note saying which id it had until today. The pending-keypair
    file, the lorastats region memo and the health history follow (a
    history NEW already has is kept). Afterwards it says whether the
    template's admin_nodes names OLD (never editing it). OLD and NEW are ids,
    not short names. Without OLD, lists
    the nodes the stored mesh network key data shows on their key-derived
    id, with the command to run for each, and changes nothing.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        old: The node id whose row moves, ``None`` to list the candidates.
        new: The node id it moves to, ``None`` to derive it from OLD's key.
        force: Whether to skip the key-derived-id proof, from ``--force``.
        yes: Whether to assume yes to the confirmation, from ``-y``/``--yes``.
        discard_extra_content: Whether to save over content mesh does not
            keep, from ``--discard-extra-content``.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        NodeNotFoundError: If OLD has no row.
        RenumberRefusedError: If a guard refuses the move (exit code 4).
        click.Abort: If the operator declines the confirmation prompt.
        click.UsageError: If a moving option is given without OLD (exit code 2).
    """
    if old is None:
        given = [
            flag
            for flag, value in (
                ("--force", force),
                ("--yes", yes),
                ("--discard-extra-content", discard_extra_content),
            )
            if value
        ]
        if given:
            raise click.UsageError(
                f"{', '.join(given)} only applies to a move: name OLD (a list changes nothing)."
            )
        list_candidates(ctx, json_output=json_output)
        return
    ctx = ctx.with_assume_yes(yes)
    with ctx.open_database(for_write=True, discard_extra_content=discard_extra_content) as db:
        pending = pending_keys.load_pending(db.path, old)
        pending_public = pending.public if pending is not None else None
        derived = None
        if new is None:
            derived = derive_new_id(db.nodes, db.keys, old=old, pending_public=pending_public)
            new = derived.new
        check_renumber(
            db.nodes,
            db.keys,
            old=old,
            new=new,
            pending_public=pending_public,
            new_has_pending=pending_keys.load_pending(db.path, new) is not None,
            force=force,
        )
        if not ctx.confirm(_question(old, new, derived), default=False):
            raise click.Abort()
        moved = renumber_rows(
            db.nodes,
            db.keys,
            old=old,
            new=new,
            now=datetime.now(tz=UTC),
            derived=is_derived_id(db.keys, old=old, new=new, pending_public=pending_public),
        )
        db.db.save()
        # The headline first: whatever follows the save (and may warn) comes after it.
        ctx.success(f"Renumbered {old.display} to {new.display}.")
        if moved.keys:
            ctx.info(f"Keys: {', '.join(moved.keys)}.")
        if moved.referencing:
            ctx.info(f"Admin key references rewritten on: {', '.join(moved.referencing)}.")
        pending_path = _move_pending(ctx, db.path, old, new) if pending is not None else None
        if pending_path is not None:
            ctx.info(f"Pending keypair moved to {pending_path}.")
    followed = follow_renumber(ctx, old, new)
    in_template = _admin_nodes_hint(ctx, moved)
    if json_output:
        echo_json(
            {
                "old": old.hex,
                "new": new.hex,
                "derived_from": None if derived is None else derived.source.value,
                "keys": list(moved.keys),
                "referencing": list(moved.referencing),
                "note": moved.note,
                "pending_keypair": str(pending_path) if pending_path is not None else None,
                "region_memo": followed.region,
                "template_admin_nodes": in_template,
                "health_history": None
                if followed.history in (None, HistoryMove.NOTHING)
                else followed.history.value,
                "discarded_extra_content": discarded_json(db.discarded),
            }
        )

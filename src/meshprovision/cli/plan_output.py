"""Printing a change plan and the device's client notifications.

Split out of :mod:`meshprovision.cli.provision` for size; that module
re-exports :func:`render_plan` unchanged.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from meshprovision.cli.common import echo_json
from meshprovision.cli.db_discard import discarded_json
from meshprovision.provisioning import plan_render
from meshprovision.provisioning.device_notices import more_notifications_line, notifications_json

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from meshprovision.cli.common import CliContext
    from meshprovision.cli.db_discard import DiscardedContent
    from meshprovision.provisioning import plan as plan_mod
    from meshprovision.provisioning import repair
    from meshprovision.provisioning.device_notices import DeviceNotification

__all__ = ["render_plan", "summarize_notifications", "warn_notifications"]


def warn_notifications(
    ctx: CliContext, notifications: Sequence[DeviceNotification], *, dropped: int = 0
) -> None:
    """Print each client notification the device sent, one warning line each.

    Args:
        ctx: The shared CLI context.
        notifications: The notifications, in arrival order.
        dropped: How many more arrived than the log kept (one closing line).
    """
    for notification in notifications:
        ctx.warn(f"device notification: {notification.line()}")
    if dropped:
        ctx.warn(more_notifications_line(dropped))


def summarize_notifications(
    ctx: CliContext, notifications: Sequence[DeviceNotification], *, dropped: int = 0
) -> None:
    """Print the run's full list of client notifications, after everything else.

    Human output only: each was already printed as it arrived, but a
    notification answering a write lands between the apply's own lines, so
    the run ends with all of them in one place. ``--json`` keeps its one
    document, which holds only those received before the plan.

    Args:
        ctx: The shared CLI context.
        notifications: Every notification the log kept this run, in
            arrival order.
        dropped: How many more arrived than the log kept (one closing line).
    """
    if not notifications:
        return
    ctx.info(f"Device notifications this run ({len(notifications) + dropped}):")
    for notification in notifications:
        ctx.info(f"  {notification.line()}")
    if dropped:
        ctx.info(f"  {more_notifications_line(dropped)}")


def render_plan(
    ctx: CliContext,
    change_plan: plan_mod.ChangePlan,
    *,
    drifts: Sequence[repair.Drift] = (),
    json_output: bool = False,
    notifications: Sequence[DeviceNotification] = (),
    dropped_notifications: int = 0,
    discarded: DiscardedContent | None = None,
    mesh_key_check: Mapping[str, object] | None = None,
) -> None:
    """Render a change plan (and any pre-existing drift) for the operator.

    A thin dispatcher: the actual line-building is pure and lives in
    :mod:`meshprovision.provisioning.plan_render`, so it is reusable and
    testable without a :class:`CliContext`.

    Args:
        ctx: The shared CLI context.
        change_plan: The plan to render.
        drifts: Drifts detected against the database before the plan was
            built, when the node was already provisioned.
        json_output: When ``True``, emit a single JSON document on STDOUT
            and nothing else there; otherwise render human text, mostly
            to STDERR (the change-list lines themselves go to STDOUT via
            :meth:`~meshprovision.cli.common.CliContext.print_out`, so a
            ``--dry-run`` plan stays diffable without ``--json``).
        notifications: The client notifications the device sent before
            the plan was built (``device_notifications`` in ``--json``;
            warning lines otherwise).
        dropped_notifications: How many more arrived than the log kept
            (one warning line on STDERR, ``--json`` or not).
        discarded: What ``--discard-extra-content`` lets the save delete
            (``discarded_extra_content`` in ``--json``).
        mesh_key_check: The pre-flight mesh key check
            (``mesh_key_check`` in ``--json``, ``null`` when it did not run;
            its text lines were already printed).
    """
    if json_output:
        document = plan_render.plan_to_json_dict(change_plan, drifts=drifts)
        document["device_notifications"] = notifications_json(notifications)
        document["discarded_extra_content"] = discarded_json(discarded)
        document["mesh_key_check"] = None if mesh_key_check is None else dict(mesh_key_check)
        if dropped_notifications:
            ctx.warn(more_notifications_line(dropped_notifications))
        echo_json(document)
        return

    warn_notifications(ctx, notifications, dropped=dropped_notifications)
    for line in plan_render.describe_plan(change_plan, drifts=drifts):
        if line.kind is plan_render.PlanLineKind.WARNING:
            ctx.warn(line.text)
        elif line.kind is plan_render.PlanLineKind.CHANGE:
            ctx.print_out(line.text)
        else:
            ctx.info(line.text)

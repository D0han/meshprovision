"""``mesh provision``'s fleet and name options, and what it says about them.

The rules are in :mod:`meshprovision.provisioning.node_fleet`; this module
declares the options and prints. ``mesh admin bootstrap`` has none of the
options, but provisions a node as the fleet its row names, too.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Final, TypeVar

import click

from meshprovision.cli.fleet_options import fleet_callback, given_name_callback
from meshprovision.name_pattern import LONG_NAME_MAX_BYTES, SHORT_NAME_MAX_BYTES
from meshprovision.provisioning.node_fleet import NodeTemplates, name_holders

if TYPE_CHECKING:
    from meshprovision.cli.common import CliContext
    from meshprovision.cli.provision_apply import ProvisionOptions
    from meshprovision.config.template import TemplateConfig
    from meshprovision.db.nodes import NodeRecord, NodeRepository
    from meshprovision.nodeid import NodeId
    from meshprovision.provisioning.node_fleet import FleetChoice

__all__ = [
    "fleet_and_name_options",
    "load_node_templates",
    "pick_fleet",
    "warn_not_recorded",
    "warn_taken_names",
]

F = TypeVar("F", bound=Callable[..., Any])

_OPTIONS: Final = (
    click.option(
        "--fleet",
        "fleet",
        metavar="NAME",
        default=None,
        callback=fleet_callback,
        help=(
            "Provision the node as one of this fleet of fleets.yaml, and record it in the "
            "database once that succeeds. Default: the fleet its row names."
        ),
    ),
    click.option(
        "--short-name",
        default=None,
        callback=given_name_callback,
        help=f"Give the node this short name, at most {SHORT_NAME_MAX_BYTES} bytes.",
    ),
    click.option(
        "--long-name",
        default=None,
        callback=given_name_callback,
        help=f"Give the node this long name, at most {LONG_NAME_MAX_BYTES} bytes.",
    ),
)


def fleet_and_name_options(func: F) -> F:
    """Attach ``--fleet``, ``--short-name`` and ``--long-name`` to a command."""
    for option in reversed(_OPTIONS):
        func = option(func)
    return func


def load_node_templates(
    ctx: CliContext, template: TemplateConfig, *, requested: str | None = None
) -> NodeTemplates:
    """Validate every fleet, and the one asked for, before anything is connected.

    Args:
        ctx: The shared CLI context.
        template: The already-loaded template.
        requested: The fleet from ``--fleet``, or ``None``.

    Returns:
        The template of every fleet.

    Raises:
        TemplateValidationError: If the fleets file is not valid, or does
            not define ``requested`` (exit code 2).
        PlanConflictError: If ``requested`` is a ``manage: false`` fleet.
    """
    templates = NodeTemplates.load(ctx.settings.template_path, template)
    if requested is not None:
        templates.require_managed(requested)
    return templates


def pick_fleet(
    ctx: CliContext,
    templates: NodeTemplates,
    record: NodeRecord | None,
    *,
    requested: str | None,
) -> FleetChoice:
    """Pick the connected node's fleet, and say which it is.

    Args:
        ctx: The shared CLI context.
        templates: The template of every fleet.
        record: The node's row, or ``None``.
        requested: The fleet from ``--fleet``, or ``None``.

    Returns:
        The choice. Nothing is printed when no fleet applies; else its name
        and the warnings its settings add to the template's own.

    Raises:
        TemplateValidationError: If the row's fleet is not defined (exit code 2).
        PlanConflictError: If the row's fleet is a ``manage: false`` one.
    """
    choice = templates.choose(record, requested=requested)
    if choice.name is None:
        return choice
    recorded = record.fleet if record is not None else ""
    note = ""
    if recorded != choice.name:
        note = f" (in the database: {recorded or 'none'}; changed when this run succeeds)"
    ctx.info(f"Fleet: {choice.name}{note}")
    inherited = templates.template.collect_warnings()
    for warning in choice.template.collect_warnings():
        if warning not in inherited:
            ctx.warn(f"fleet {choice.name}: {warning.message}")
    return choice


def warn_taken_names(
    ctx: CliContext, nodes: NodeRepository, node: NodeId, opts: ProvisionOptions
) -> None:
    """Warn when a name given by hand is another active node's."""
    for line in name_holders(nodes, node, short_name=opts.short_name, long_name=opts.long_name):
        ctx.warn(line)


def warn_not_recorded(ctx: CliContext, opts: ProvisionOptions) -> None:
    """After a run that did not finish, name the options the next one needs again.

    The database holds none of them then, so a plain re-run would plan
    another template or another name.
    """
    given = (
        ("--fleet", opts.fleet),
        ("--short-name", opts.short_name),
        ("--long-name", opts.long_name),
    )
    again = shlex.join(part for option, value in given if value for part in (option, value))
    if again:
        ctx.warn(f"Unless the database was updated, give the next run the same options: {again}")

"""``mesh template`` group -- ``validate``.

``mesh db verify`` already runs a template cross-check as part of
validating a database, but that requires an existing, loadable ``.ods``
file and deliberately *degrades* a template failure to a warning (see its
own docstring) -- verifying a database has to keep working even with a
broken template. There was previously no fast, device-free,
database-free way to just check "is my template valid" on its own.
``mesh template validate`` is exactly that: it calls
:func:`~meshprovision.config.template.load_template` directly (via
:meth:`~meshprovision.cli.common.CliContext.load_template`, the same
loader every other command uses) and lets a template failure be the
command's own real, non-degraded result. The fleets beside the template
(:mod:`meshprovision.config.fleets`) are part of it: each one's settings
are laid over the template and validated the same way.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import click

from meshprovision.cli.common import (
    CONTEXT_SETTINGS,
    echo_json,
    handle_cli_errors,
    pass_cli,
)
from meshprovision.cli.help_format import MeshGroup
from meshprovision.cli.next_steps import print_next
from meshprovision.config.fleets import NameSource, read_fleets
from meshprovision.hints import after_template

if TYPE_CHECKING:
    from collections.abc import Iterable

    from meshprovision.cli.common import CliContext
    from meshprovision.config.fleets import Fleets
    from meshprovision.config.template import TemplateConfig
    from meshprovision.name_pattern import TemplateWarning

__all__ = [
    "template",
    "template_validate",
]


@click.group(name="template", cls=MeshGroup, context_settings=CONTEXT_SETTINGS)
def template() -> None:
    """Provisioning template file operations."""


def _warnings_json(warnings: Iterable[TemplateWarning]) -> list[dict[str, object]]:
    """Render template warnings for ``--json``."""
    return [{"code": w.code, "message": w.message, "field": w.field} for w in warnings]


def _check_fleets(
    ctx: CliContext, fleets: Fleets, template: TemplateConfig
) -> list[dict[str, object]]:
    """Validate every fleet over the template, print its own warnings, describe it."""
    inherited = template.collect_warnings()
    entries: list[dict[str, object]] = []
    for name, rules in fleets.rules.items():
        # An unmanaged fleet has no settings: its result is the template itself.
        merged = fleets.template_for(name, template)
        own = [warning for warning in merged.collect_warnings() if warning not in inherited]
        for warning in own:
            ctx.warn(f"fleet {name}: {warning.message}")
        uses_patterns = rules.manage and rules.names is NameSource.PATTERN
        entries.append(
            {
                "fleet": name,
                **rules.summary(),
                "short_name_pattern": merged.short_name_pattern if uses_patterns else None,
                "long_name_pattern": merged.long_name_pattern if uses_patterns else None,
                "warnings": _warnings_json(own),
            }
        )
    return entries


@template.command(name="validate")
@click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
@pass_cli
@handle_cli_errors
def template_validate(ctx: CliContext, *, json_output: bool) -> None:
    """Validate the configured provisioning template, with no database or device needed.

    Uses whichever template path ``--template-path``/
    ``MESHPROVISION_TEMPLATE_PATH``/``.env`` resolves to, exactly like
    every other command -- there is no separate override here. A
    fleets.yaml in the same directory is validated too, every fleet in it.

    Args:
        ctx: The shared CLI context, injected by :data:`~meshprovision.
            cli.common.pass_cli`.
        json_output: Whether to emit JSON, from ``--json``.

    Raises:
        TemplateValidationError: If the template file is missing, not
            UTF-8, not valid YAML, or fails :class:`~meshprovision.config.
            template.TemplateConfig` validation; or if the fleets file, or
            the template with one fleet's settings over it, does.
        NamePatternError: If a name pattern overflows its firmware byte
            limit.
        NameCapacityError: If a name pattern's namespace capacity is
            below the configured floor.
    """
    tmpl = ctx.load_template()
    fleets = read_fleets(ctx.settings.template_path)
    fleet_entries = [] if fleets is None else _check_fleets(ctx, fleets, tmpl)

    ctx.success(f"Template OK: {ctx.settings.template_path}")
    if fleets is not None:
        ctx.success(f"Fleets OK: {fleets.path} ({', '.join(fleets.rules) or 'no fleet in it'})")
    if not json_output:
        ctx.require_report_written()
    if json_output:
        echo_json(
            {
                "template_path": str(ctx.settings.template_path),
                "admin_nodes": list(tmpl.admin_nodes),
                "short_name_pattern": tmpl.short_name_pattern,
                "long_name_pattern": tmpl.long_name_pattern,
                "warnings": _warnings_json(tmpl.collect_warnings()),
                "fleets_path": None if fleets is None else str(fleets.path),
                "fleets": fleet_entries,
            }
        )
    hints = after_template(tmpl.admin_nodes, has_database=ctx.settings.db_path.is_file())
    print_next(ctx, hints, json_output=json_output)

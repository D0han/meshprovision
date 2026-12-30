"""The options that ``mesh dm`` and ``mesh probe`` share."""

from __future__ import annotations

import click

__all__ = ["json_option", "yes_option"]

json_option = click.option(
    "--json", "json_output", is_flag=True, default=False, help="Emit JSON instead of human text."
)
"""``--json``."""

yes_option = click.option(
    "-y",
    "--yes",
    is_flag=True,
    default=False,
    help="Has no effect any more: nothing is asked. Kept for older scripts.",
)
"""``--yes`` of a command that asks nothing."""

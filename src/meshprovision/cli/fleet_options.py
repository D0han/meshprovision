"""Parsing of the fleet and node-name options, shared by ``mesh fleet`` and ``mesh provision``."""

from __future__ import annotations

import unicodedata
from typing import Final

import click

from meshprovision.fleet import canonical_fleet, fleet_problem
from meshprovision.name_pattern import LONG_NAME_MAX_BYTES, SHORT_NAME_MAX_BYTES

__all__ = ["fleet_callback", "given_name_callback", "name_callback"]

_NAME_MAX_BYTES: Final[dict[str, int]] = {
    "short_name": SHORT_NAME_MAX_BYTES,
    "long_name": LONG_NAME_MAX_BYTES,
}


def fleet_callback(ctx: click.Context, param: click.Parameter, value: str | None) -> str | None:
    """Parse ``--fleet``, failing as a usage error on text that is no fleet name."""
    del ctx
    if value is None:
        return None
    problem = fleet_problem(value)
    if problem is None and not value.strip():
        problem = "a fleet name is needed"
    if problem is not None:
        raise click.BadParameter(problem, param=param)
    return canonical_fleet(value)


def name_callback(ctx: click.Context, param: click.Parameter, value: str) -> str:
    """Parse a node name, failing as a usage error on one the firmware would cut."""
    del ctx
    name = value.strip()
    limit = _NAME_MAX_BYTES[param.name or ""]
    size = len(name.encode("utf-8", "surrogatepass"))
    if size > limit:
        raise click.BadParameter(f"it is {size} bytes, over the limit of {limit}.", param=param)
    if any(unicodedata.category(char) in ("Cc", "Cs") for char in name):
        raise click.BadParameter("it holds a control character.", param=param)
    return name


def given_name_callback(
    ctx: click.Context, param: click.Parameter, value: str | None
) -> str | None:
    """Parse a node name to write to a device: like :func:`name_callback`, but never blank."""
    if value is None:
        return None
    name = name_callback(ctx, param, value)
    if not name:
        raise click.BadParameter("a name is needed.", param=param)
    return name

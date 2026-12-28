"""Parsing of the fleet and node-name options the commands share."""

from __future__ import annotations

import unicodedata
from typing import Final

import click

from meshprovision.fleet import canonical_fleet, fleet_problem
from meshprovision.name_pattern import LONG_NAME_MAX_BYTES, SHORT_NAME_MAX_BYTES

__all__ = ["fleet_callback", "fleets_callback", "given_name_callback", "name_callback"]

_NAME_MAX_BYTES: Final[dict[str, int]] = {
    "short_name": SHORT_NAME_MAX_BYTES,
    "long_name": LONG_NAME_MAX_BYTES,
}


_INVISIBLE_CATEGORIES: Final[frozenset[str]] = frozenset({"Cf", "Mn", "Me", "Zs", "Zl", "Zp"})
"""Unicode categories that draw nothing of their own: formatting (U+200B), marks and spaces."""

_BLANK_LETTERS: Final[frozenset[str]] = frozenset("\u115f\u1160\u2800\u3164\uffa0")
"""Characters that count as letters or symbols but are drawn blank."""


def _is_invisible(name: str) -> bool:
    """Whether no character of a name can be seen."""
    return all(
        char in _BLANK_LETTERS or unicodedata.category(char) in _INVISIBLE_CATEGORIES
        for char in name
    )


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


def fleets_callback(
    ctx: click.Context, param: click.Parameter, value: tuple[str, ...]
) -> tuple[str, ...]:
    """Parse a repeatable ``--fleet`` like :func:`fleet_callback`, each fleet once."""
    parsed = (fleet_callback(ctx, param, name) for name in value)
    return tuple(dict.fromkeys(name for name in parsed if name is not None))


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
    if name and _is_invisible(name):
        raise click.BadParameter("it has no visible character.", param=param)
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

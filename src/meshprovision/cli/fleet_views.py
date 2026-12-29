"""The fleets as the read-only reports use them: ``--fleet``, their settings, warnings.

``mesh status``, ``mesh health``, ``mesh db list`` and ``mesh fleet
firmware`` only show nodes, so a fleet that no ``fleets.yaml`` explains (no
file, not in it, or a file that does not load) is a warning here, never a
refusal as in ``mesh provision``. Nothing is said of the file while no
reported node is in a fleet.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, ParamSpec, TypeVar

import click

from meshprovision.cli.common import template_hints
from meshprovision.cli.fleet_options import fleets_callback
from meshprovision.config.fleets import fleets_path, read_fleets
from meshprovision.errors import MeshprovisionError, SettingsError
from meshprovision.status.fleets import FleetScope, TemplateHints

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.cli.common import CliContext
    from meshprovision.config.fleets import Fleets
    from meshprovision.config.template import TemplateConfig
    from meshprovision.nodeid import NodeId

__all__ = [
    "FleetViews",
    "defined_fleets",
    "fleet_filter_option",
    "fleet_text",
    "load_fleet_views",
]

_BY_TEMPLATE: Final[str] = "judged with the template's own settings"
"""How a report judges nodes without their fleet's settings, when there is a template."""

_AS_NORMAL: Final[str] = "watched as normal unless their own watch cell says otherwise"
"""How it watches them without their fleet's level."""

P = ParamSpec("P")
R = TypeVar("R")


def fleet_filter_option(*, help_text: str) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Build the repeatable ``--fleet`` option of a report.

    Args:
        help_text: The option's help.

    Returns:
        The decorator; the command gets the names as ``fleets``.
    """
    return click.option(
        "--fleet",
        "fleets",
        multiple=True,
        metavar="NAME",
        callback=fleets_callback,
        help=help_text,
    )


def fleet_text(names: Iterable[str]) -> str:
    """Name some fleets in a sentence.

    Args:
        names: The fleets.

    Returns:
        ``fleet town``, or ``fleets hills, town``.
    """
    listed = tuple(names)
    return f"fleet{'s' if len(listed) > 1 else ''} {', '.join(listed)}"


def defined_fleets(ctx: CliContext, *, managed: bool = False) -> tuple[str, ...]:
    """Name the fleets that ``fleets.yaml`` defines, for a hint.

    Args:
        ctx: The shared CLI context.
        managed: Leave out those with ``manage: false``.

    Returns:
        The names, none without a file or with one that does not load.
    """
    try:
        fleets = read_fleets(ctx.settings.template_path)
    except MeshprovisionError:
        return ()
    if fleets is None:
        return ()
    return tuple(name for name, rules in fleets.rules.items() if rules.manage or not managed)


@dataclass(frozen=True, slots=True)
class FleetViews:
    """The fleets file as one report sees it.

    Attributes:
        scope: What the report's options take from it.
        path: Where the file is, or would be.
        found: Whether there is a file.
        problem: Why the file did not load, or ``None``.
        broken: Why a fleet's settings did not load, by fleet.
        fallback: What the warnings say of the nodes of a fleet that is not
            known, ``""`` for a report that does not judge them.
    """

    scope: FleetScope
    path: Path
    found: bool
    problem: str | None
    broken: Mapping[str, str]
    fallback: str

    def warnings(self, fleets: Iterable[str]) -> tuple[str, ...]:
        """Say which of the reported nodes' fleets are not explained.

        Args:
            fleets: The ``fleet`` cell of every reported node.

        Returns:
            The warnings; none when no node is in a fleet.
        """
        counts = Counter(fleet for fleet in fleets if fleet)
        if not counts:
            return ()
        if self.problem is not None and self.scope.only:
            return ()  # load_fleet_views warned
        if self.problem is not None:
            return (self.file_warning(),)
        unknown = sorted(counts.keys() - self.scope.defined)
        broken = tuple(
            f"Not using the settings of fleet {name} (its nodes are {_BY_TEMPLATE}): "
            f"{self.broken[name]}"
            for name in sorted(counts.keys() & self.broken.keys())
        )
        if not unknown:
            return broken
        listed = ", ".join(f"{name!r} ({counts[name]} node(s))" for name in unknown)
        lead = (
            f"{self.path} does not define fleet {listed}."
            if self.found
            else f"There is no {self.path} to say what fleet {listed} is."
        )
        ending = f" Those nodes are {self.fallback}." if self.fallback else ""
        return (f"{lead}{ending}", *broken)

    def file_warning(self) -> str:
        """Say that the file does not load.

        What is done instead comes before the reason, whose last line may be
        a hint or point into the file.

        Returns:
            The warning.
        """
        instead = f" (the nodes in a fleet are {self.fallback})" if self.fallback else ""
        return f"Not using the fleets file{instead}: {self.problem}"


def _overlays(
    fleets: Fleets, template: TemplateConfig
) -> tuple[dict[str, TemplateHints], dict[str, str]]:
    """Take each fleet's hints, or why its settings do not load."""
    hints: dict[str, TemplateHints] = {}
    broken: dict[str, str] = {}
    for name in fleets.rules:
        try:
            hints[name] = template_hints(fleets.template_for(name, template))
        except MeshprovisionError as exc:
            broken[name] = exc.user_message
    return hints, broken


def load_fleet_views(
    ctx: CliContext,
    *,
    only: tuple[str, ...],
    template: TemplateConfig | None = None,
    nodes: tuple[NodeId, ...] = (),
    judges: bool = True,
) -> FleetViews:
    """Read the fleets beside the template for a report.

    Args:
        ctx: The shared CLI context.
        only: The fleets from ``--fleet``.
        template: The template, when one was read.
        nodes: The nodes the operator named.
        judges: Whether the report judges the nodes it shows.

    Returns:
        The fleets; a file that does not load defines none.

    Raises:
        SettingsError: If both nodes and fleets were named.
    """
    if only and nodes:
        raise SettingsError(
            "--fleet cannot be used together with named nodes.",
            hint="Name the nodes, or their fleet, not both.",
        )
    path = ctx.settings.template_path
    fleets: Fleets | None = None
    problem: str | None = None
    try:
        fleets = read_fleets(path)
    except MeshprovisionError as exc:
        problem = exc.user_message
    fallback = _AS_NORMAL if template is None else f"{_BY_TEMPLATE}, and {_AS_NORMAL}"
    hints, broken = ({}, {}) if fleets is None or template is None else _overlays(fleets, template)
    views = FleetViews(
        scope=FleetScope(
            only=only,
            defined=frozenset() if fleets is None else frozenset(fleets.rules),
            hints=hints,
            watch={}
            if fleets is None
            else {name: rules.watch for name, rules in fleets.rules.items()},
        ),
        path=fleets_path(path),
        found=fleets is not None,
        problem=problem,
        broken=broken,
        fallback=fallback if judges else "",
    )
    if only and problem is not None:
        # Before the fleets are looked up: it may be why one of them is not known.
        ctx.warn(views.file_warning())
    return views

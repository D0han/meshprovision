"""The fleets as the read-only reports use them: ``--fleet``, their settings, warnings.

``mesh status``, ``mesh health`` and ``mesh db list`` only show nodes, so a
fleet that no ``fleets.yaml`` explains (no file, not in it, or a file that
does not load) is a warning here, never a refusal as in ``mesh provision``.
Nothing is said of the file while no reported node is in a fleet.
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

__all__ = ["FleetViews", "fleet_filter_option", "fleet_text", "load_fleet_views"]

_FALLBACK: Final[str] = " Those nodes are judged with the template's own settings."
"""What a report that judges nodes does without a fleet's settings."""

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


@dataclass(frozen=True, slots=True)
class FleetViews:
    """The fleets file as one report sees it.

    Attributes:
        scope: What the report's options take from it.
        path: Where the file is, or would be.
        found: Whether there is a file.
        problem: Why the file did not load, or ``None``.
        broken: Why a fleet's settings did not load, by fleet.
        fallback: What the warnings say is used instead, ``""`` for nothing.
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
            return (f"Not using the fleets file: {self.problem}{self.fallback}",)
        unknown = sorted(counts.keys() - self.scope.defined)
        broken = tuple(
            f"Not using the settings of fleet {name}: {self.broken[name]}{self.fallback}"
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
        return (f"{lead}{self.fallback}", *broken)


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
) -> FleetViews:
    """Read the fleets beside the template for a report.

    Args:
        ctx: The shared CLI context.
        only: The fleets from ``--fleet``.
        template: The template, for a report that judges nodes by it.
        nodes: The nodes the operator named.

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
    fallback = "" if template is None else _FALLBACK
    if only and problem is not None:
        # Before the fleets are looked up: it may be why one of them is not known.
        ctx.warn(f"Not using the fleets file: {problem}{fallback}")
    hints, broken = ({}, {}) if fleets is None or template is None else _overlays(fleets, template)
    return FleetViews(
        scope=FleetScope(
            only=only,
            defined=frozenset() if fleets is None else frozenset(fleets.rules),
            hints=hints,
        ),
        path=fleets_path(path),
        found=fleets is not None,
        problem=problem,
        broken=broken,
        fallback=fallback,
    )

"""Which fleet a node is provisioned as, and what that decides: its template and names.

The pure half of ``mesh provision --fleet``. Everything the operator wrote
(the template, and each fleet laid over it) is validated by
:meth:`NodeTemplates.load` before a device is connected; which of it applies
is only known with the node's id, and :meth:`NodeTemplates.choose` says so.

For a node in no fleet the choice is the template object itself and the names
are allocated as ever: a fleet changes nothing for a node that has none. A
row's fleet that is defined nowhere, also because there is no
``fleets.yaml``, is refused: the plain template could be the wrong one, or
the node a friend's. The admin-key settings are the same in
every fleet (:mod:`meshprovision.config.fleets` refuses them in ``set``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from meshprovision.config.fleets import NameSource, fleets_path, read_fleets
from meshprovision.errors import PlanConflictError, TemplateValidationError
from meshprovision.provisioning.pipeline import allocate_names

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path

    from meshprovision.config.fleets import FleetRules, Fleets
    from meshprovision.config.template import TemplateConfig
    from meshprovision.db.nodes import NodeRecord, NodeRepository
    from meshprovision.nodeid import NodeId

__all__ = [
    "FleetChoice",
    "NodeTemplates",
    "choose_names",
    "name_holders",
]


@dataclass(frozen=True, slots=True)
class FleetChoice:
    """What one node is provisioned with.

    Attributes:
        name: The fleet, or ``None`` when none applies.
        template: The template with that fleet's settings over it.
        names: Where the node's names come from.
    """

    name: str | None
    template: TemplateConfig
    names: NameSource = NameSource.PATTERN


@dataclass(frozen=True, slots=True)
class NodeTemplates:
    """The template and every fleet's version of it, all validated.

    Attributes:
        template: The template itself, for a node in no fleet.
        path: Where the fleets file is, or would be.
        fleets: The fleets file, or ``None`` when there is none.
        by_fleet: The template of each fleet the file defines.
    """

    template: TemplateConfig
    path: Path
    fleets: Fleets | None = None
    by_fleet: Mapping[str, TemplateConfig] = field(default_factory=dict)

    @classmethod
    def load(cls, template_path: Path, template: TemplateConfig) -> NodeTemplates:
        """Read the fleets beside the template and lay each over it.

        Args:
            template_path: The template's path, as configured.
            template: The already-loaded template.

        Returns:
            The templates; only ``template`` when there is no fleets file.

        Raises:
            TemplateValidationError: If the file, or the template of any
                fleet in it, is not valid.
        """
        path = fleets_path(template_path)
        fleets = read_fleets(template_path)
        if fleets is None:
            return cls(template, path)
        return cls(
            template,
            path,
            fleets,
            {name: fleets.template_for(name, template) for name in fleets.rules},
        )

    def require_managed(self, name: str) -> FleetRules:
        """Look up a fleet whose settings are needed.

        Args:
            name: The fleet's name.

        Returns:
            What the file says about it.

        Raises:
            TemplateValidationError: If no fleets file defines it (exit code 2).
            PlanConflictError: If it is a ``manage: false`` fleet (exit code 5).
        """
        if self.fleets is None:
            raise TemplateValidationError(
                f"There is no {self.path}, so fleet {name!r} has no settings.",
                field="fleet",
                hint="Create the file (`mesh template validate` checks it), or leave out --fleet.",
            )
        rules = self.fleets.rules.get(name)
        if rules is None:
            raise TemplateValidationError(
                f"Fleet {name!r} is not in {self.fleets.path}.",
                field="fleet",
                hint="Add it there, or name another fleet with --fleet.",
            )
        if not rules.manage:
            raise PlanConflictError(
                f"Fleet {name!r} has manage: false in {self.fleets.path}, so nothing is "
                "written to its nodes.",
                field="fleet",
                hint=(
                    "To provision this node, move it to another fleet with `mesh fleet set`, or "
                    "name that fleet with --fleet."
                ),
            )
        return rules

    def _require_defined(self, record: NodeRecord) -> None:
        """Refuse a row whose fleet no fleets file defines, naming the ways out."""
        if self.fleets is not None and record.fleet in self.fleets.rules:
            return
        node = f"Node {record.node.display} is in fleet {record.fleet!r}"
        no_fleet = f"take the node out of it with `mesh fleet set {record.node.hex} --no-fleet`"
        if self.fleets is None:
            raise TemplateValidationError(
                f"{node}, but there is no {self.path} to say what that is.",
                field="fleet",
                hint=f"Restore the file (or check --template-path), or {no_fleet}.",
            )
        raise TemplateValidationError(
            f"{node}, which {self.path} does not define.",
            field="fleet",
            hint=f"Add it there, name another fleet with --fleet NAME, or {no_fleet}.",
        )

    def choose(self, record: NodeRecord | None, *, requested: str | None) -> FleetChoice:
        """Pick what applies to one node: ``--fleet``, else its row's fleet, else the template.

        Args:
            record: The node's row, or ``None`` when it has none.
            requested: The fleet from ``--fleet``, or ``None``.

        Returns:
            The choice.

        Raises:
            TemplateValidationError: If the fleet is not defined, or there
                is no fleets file.
            PlanConflictError: If its nodes are only observed.
        """
        name = requested
        if name is None and record is not None and record.fleet:
            name = record.fleet
            self._require_defined(record)
        if name is None:
            return FleetChoice(None, self.template)
        rules = self.require_managed(name)
        return FleetChoice(name, self.by_fleet[name], rules.names)


def choose_names(
    nodes: NodeRepository,
    choice: FleetChoice,
    *,
    existing: NodeRecord | None,
    rename: bool,
    short_name: str | None = None,
    long_name: str | None = None,
) -> tuple[str | None, str | None]:
    """Settle a node's names: those given, else its fleet's way of naming.

    Args:
        nodes: The node repository to check name collisions against.
        choice: The node's fleet and template.
        existing: The node's row, or ``None``.
        rename: Whether ``--rename`` was given. It allocates new names only
            where names come from the patterns.
        short_name: The name from ``--short-name``, or ``None``.
        long_name: The name from ``--long-name``, or ``None``.

    Returns:
        The short and the long name; ``None`` keeps the recorded one, as in
        :func:`~meshprovision.provisioning.pipeline.allocate_names`.

    Raises:
        NamespaceExhaustedError: If a name pattern has no unused name left.
        PlanConflictError: If the fleet's nodes are named by hand and a name
            is neither recorded nor given.
    """
    if short_name is not None and long_name is not None:
        return short_name, long_name
    if choice.names is NameSource.MANUAL:
        missing = [
            option
            for option, given, recorded in (
                ("--short-name", short_name, existing.short_name if existing else ""),
                ("--long-name", long_name, existing.long_name if existing else ""),
            )
            if given is None and not recorded
        ]
        if missing:
            options = " and ".join(missing)
            raise PlanConflictError(
                f"The nodes of fleet {choice.name!r} are named by hand (names: manual), and "
                "this node has no such name in the database.",
                field=missing[0].removeprefix("--").replace("-", "_"),
                hint=f"Name it: run `mesh provision` with {options}.",
            )
        return short_name, long_name
    allocated_short, allocated_long = allocate_names(
        nodes, choice.template, existing=existing, rename=rename
    )
    return (
        allocated_short if short_name is None else short_name,
        allocated_long if long_name is None else long_name,
    )


def name_holders(
    nodes: NodeRepository, node: NodeId, *, short_name: str | None, long_name: str | None
) -> tuple[str, ...]:
    """Find the active nodes that already have a name given by hand.

    Args:
        nodes: The node repository.
        node: The node being named.
        short_name: The name from ``--short-name``, or ``None``.
        long_name: The name from ``--long-name``, or ``None``.

    Returns:
        One sentence per name and node that has it, capitals ignored.
    """
    return tuple(
        f"{label} {given!r} is already the name of {record.node.display}."
        for label, given, attribute in (
            ("Short name", short_name, "short_name"),
            ("Long name", long_name, "long_name"),
        )
        if given is not None
        for record in nodes.all()
        if not record.is_archived
        and record.node_id != node.hex
        and getattr(record, attribute).casefold() == given.casefold()
    )

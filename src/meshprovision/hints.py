"""What to do next: the hints a command prints once it is done.

One function per situation. Each takes plain facts and returns up to three
:class:`Hint`, none when there is nothing useful to say: a command that the
current state would refuse is not named, nor is a value made up. What nobody
told mesh is a :class:`Slot` such as ``<GATEWAY>``, for the reader to fill in.

The hints of ``mesh dm`` and ``mesh ota`` are in :mod:`meshprovision.hints_dm`.
Printing them, and what the user typed, is :mod:`meshprovision.cli.next_steps`.
Pure: no I/O and no clock.
"""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

__all__ = [
    "FLEET",
    "GATEWAY",
    "NODE",
    "PACKAGE",
    "Hint",
    "Slot",
    "StaleNode",
    "after_adopt",
    "after_bootstrap",
    "after_db_verify",
    "after_dry_run",
    "after_fleet_add",
    "after_fleet_list",
    "after_fleet_set",
    "after_provision",
    "after_recorded",
    "after_scan",
    "after_setup",
    "after_stale",
    "after_template",
    "mesh_line",
    "named",
]

_MAX_NAMED: Final[int] = 5
"""How many names one hint lists before it cuts the list short."""


class Slot(str):
    """A word of a command line that the reader has to fill in; never quoted."""

    __slots__ = ()


NODE: Final[Slot] = Slot("<NODE>")
GATEWAY: Final[Slot] = Slot("<GATEWAY>")
FLEET: Final[Slot] = Slot("<FLEET>")
PACKAGE: Final[Slot] = Slot("<PACKAGE.zip>")


@dataclass(frozen=True, slots=True)
class Hint:
    """One thing to do next.

    Attributes:
        text: Why, and when, in a sentence without a line break.
        command: The command line, ready to copy; ``""`` for a step that is
            done outside mesh.
    """

    text: str
    command: str = ""


def mesh_line(*words: str) -> str:
    """Return a ``mesh`` command line, each word quoted for a shell except a :class:`Slot`.

    Args:
        *words: The subcommand and its arguments.
    """
    return " ".join(
        ["mesh", *(word if isinstance(word, Slot) else shlex.quote(word) for word in words)]
    )


def named(names: Sequence[str]) -> str:
    """List some names, cut short after :data:`_MAX_NAMED`.

    Args:
        names: The names.
    """
    more = len(names) - _MAX_NAMED
    return ", ".join(names[:_MAX_NAMED]) + (f" and {more} more" if more > 0 else "")


def after_setup() -> tuple[Hint, ...]:
    """Return what follows ``mesh init`` when every file was there already."""
    return (
        Hint("Check the template, after any edit:", mesh_line("template", "validate")),
        Hint("Check the database against it:", mesh_line("db", "verify")),
    )


def after_template(admin_labels: Sequence[str], *, has_database: bool) -> tuple[Hint, ...]:
    """Return what follows a valid template.

    Args:
        admin_labels: The template's ``admin_nodes``.
        has_database: Whether the database file exists.
    """
    if not has_database:
        return (Hint("There is no database yet. Create it:", mesh_line("init")),)
    keys = f", also for the keys of {named(admin_labels)}" if admin_labels else ""
    verify = Hint(f"Check the database against it{keys}:", mesh_line("db", "verify"))
    # With admins, whether a device can be planned depends on their keys: db verify tells.
    return (verify,) if admin_labels else (verify, _plan_a_device())


def _plan_a_device() -> Hint:
    return Hint(
        "See what would change on a device connected over USB (--host or --ble-address "
        "for another link); nothing is written:",
        mesh_line("provision", "--dry-run"),
    )


def after_db_verify(missing_admins: Sequence[str], *, has_nodes: bool) -> tuple[Hint, ...]:
    """Return what follows ``mesh db verify``, when at most admin keys are missing.

    Args:
        missing_admins: The template's admin labels without a key in the database.
        has_nodes: Whether the database has an active node.
    """
    if missing_admins:
        first = missing_admins[0]
        rest = missing_admins[1:]
        then = f" Then the same for {named(rest)}." if rest else ""
        return (
            Hint(
                f"Admin {first} has no key yet. Connect its own device and see what "
                f"registering it would do.{then}",
                mesh_line("admin", "bootstrap", "--ref", first, "--dry-run"),
            ),
        )
    status = (Hint("See which of your nodes are online:", mesh_line("status")),)
    return (_plan_a_device(), *(status if has_nodes else ()))


def after_bootstrap(ref: str, *, in_template: bool) -> tuple[Hint, ...]:
    """Return what follows an admin node that was provisioned and registered.

    Args:
        ref: Its admin label, or its id when it was given none.
        in_template: Whether the template's ``admin_nodes`` names it.
    """
    if not in_template:
        return (
            Hint(
                f"The template's admin_nodes does not list {ref}, so mesh authorizes it on no "
                "node. Add it there, then check the template:",
                mesh_line("template", "validate"),
            ),
        )
    return (
        Hint("Check that every admin label has its key now:", mesh_line("db", "verify")),
        _plan_a_device(),
    )


def after_dry_run(command: str, *, changes_device: bool) -> tuple[Hint, ...]:
    """Return what follows the dry run of a command that reads a device first.

    Args:
        command: The same command line without ``--dry-run``.
        changes_device: Whether it would change the device.
    """
    what = (
        "Apply this plan to the device; it asks first unless --yes is given:"
        if changes_device
        else "This changes nothing on the device, only the database:"
    )
    return (Hint(what, command),)


def _fleet_hint(node: str, fleets: Sequence[str]) -> Hint:
    choices = f" ({named(fleets)})" if fleets else ""
    return Hint(
        f"It is in no fleet. Put it in one{choices}:",
        mesh_line("fleet", "set", node, "--fleet", fleets[0] if len(fleets) == 1 else FLEET),
    )


def after_provision(
    node: str, *, reach: Sequence[str], peers_sent: bool, fleets: Sequence[str]
) -> tuple[Hint, ...]:
    """Return what follows a device that was provisioned and recorded.

    Args:
        node: The node's id, the one it has now.
        reach: The transport options of the run.
        peers_sent: Whether the run sent the device its peers.
        fleets: The fleets it could be put in; empty when it is in one, or when none is
            defined whose nodes mesh manages (another name would make the next run fail).
    """
    peers = Hint(
        "See which of your nodes the device does not know yet:", mesh_line("peers", *reach)
    )
    return (
        Hint("Check the database:", mesh_line("db", "verify")),
        *(() if peers_sent else (peers,)),
        *((_fleet_hint(node, fleets),) if fleets else ()),
    )


def after_adopt(node: str, *, in_fleet: bool, fleets: Sequence[str]) -> tuple[Hint, ...]:
    """Return what follows a node that was recorded as observed.

    Args:
        node: The node's id.
        in_fleet: Whether its row names a fleet.
        fleets: The fleets that ``fleets.yaml`` defines.
    """
    return (
        *(() if in_fleet else (_fleet_hint(node, fleets),)),
        Hint("See when it was last heard:", mesh_line("status", "--node", node)),
    )


def after_fleet_add(node: str) -> tuple[Hint, ...]:
    """Return what follows a node added by hand.

    Args:
        node: The node, as typed.
    """
    return (Hint("See when it was last heard:", mesh_line("status", "--node", node)),)


def after_fleet_set(fleet: str | None) -> tuple[Hint, ...]:
    """Return what follows a change of fleet or watch level.

    Args:
        fleet: The fleet the nodes were moved to, or ``None``.
    """
    if fleet is None:
        return (Hint("See the fleets as they are now:", mesh_line("fleet", "list")),)
    return (
        Hint(f"See how the nodes of {fleet} are:", mesh_line("status", "--fleet", fleet)),
        Hint(
            "See which of them run old firmware:", mesh_line("fleet", "firmware", "--fleet", fleet)
        ),
    )


def after_fleet_list(*, loose_nodes: int, has_fleets: bool) -> tuple[Hint, ...]:
    """Return what follows the list of fleets.

    Args:
        loose_nodes: How many active nodes are in no fleet.
        has_fleets: Whether there is any fleet.
    """
    loose = Hint(
        f"{loose_nodes} active node(s) are in no fleet; `mesh db list` shows which. "
        "Put them in one:",
        mesh_line("fleet", "set", NODE, "--fleet", FLEET),
    )
    firmware = Hint("See which nodes run old firmware:", mesh_line("fleet", "firmware"))
    return (*((loose,) if loose_nodes else ()), *((firmware,) if has_fleets else ()))


@dataclass(frozen=True, slots=True)
class StaleNode:
    """A node watched as critical that was not heard for too long.

    Attributes:
        node: Its id.
        answers_commands: Whether it is a managed node with LoRaOTA on record, which
            answers the commands of ``mesh dm``.
    """

    node: str
    answers_commands: bool


def after_recorded() -> tuple[Hint, ...]:
    """Return what follows a report whose sources changed the database."""
    return (
        Hint(
            "See what mesh changed in the database by itself, when and from which source:",
            mesh_line("db", "learned"),
        ),
    )


def after_scan(
    *, has_recorded: bool, has_noted: bool, has_other_key: bool, again: str = ""
) -> tuple[Hint, ...]:
    """Return what follows ``mesh db scan``, at most two hints.

    Args:
        has_recorded: Whether the database was changed.
        has_noted: Whether differences were noted for ``mesh db learned``.
        has_other_key: Whether a node was heard with another key than the recorded one, or its
            key under another id.
        again: The command that records what this run only showed, ``""`` when there is nothing.
    """
    hints: list[Hint] = []
    if again:
        hints.append(Hint("Nothing was written. To record what is marked above:", again))
    if has_other_key:
        hints.append(
            Hint(
                "See who else was heard with that key, by the websites:",
                mesh_line("network", "keys"),
            )
        )
    if has_noted:
        hints.append(
            Hint(
                "See later what differs from the database, from every source:",
                mesh_line("db", "learned", "--differs"),
            )
        )
    elif has_recorded:
        hints.extend(after_recorded())
    return tuple(hints)


def after_stale(nodes: Sequence[StaleNode], *, from_status: bool) -> tuple[Hint, ...]:
    """Return what follows a report with critical nodes that are not heard, at most two of them.

    Args:
        nodes: Those nodes.
        from_status: Whether the report is that of ``mesh status``, not ``mesh health``.
    """
    hints: list[Hint] = []
    for stale in nodes[:2]:
        if stale.answers_commands:
            hints.append(
                Hint(
                    f"{stale.node} is watched as critical and was not heard lately. See what "
                    "asking it over the radio would cost, through a gateway node of yours:",
                    mesh_line("dm", "ask", stale.node, "ver", "--gateway", GATEWAY, "--dry-run"),
                )
            )
        elif from_status:
            hints.append(
                Hint(
                    f"{stale.node} is watched as critical and was not heard lately. See its "
                    "history:",
                    mesh_line("health", stale.node),
                )
            )
        else:
            hints.append(
                Hint(
                    f"{stale.node} is watched as critical and was not heard lately. If it is "
                    "off on purpose, watch it less closely:",
                    mesh_line("fleet", "set", stale.node, "--watch", "quiet"),
                )
            )
    return tuple(hints)

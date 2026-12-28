"""Pick the ``Nodes`` rows of some fleets, for a report's ``--fleet``. Pure, reads only."""

from __future__ import annotations

from typing import TYPE_CHECKING

from meshprovision.errors import SettingsError
from meshprovision.fleet import fleet_problem

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable

    from meshprovision.db.node_record import NodeRecord

__all__ = ["select_fleets"]


def select_fleets(
    records: Iterable[NodeRecord], names: Collection[str], *, defined: Iterable[str]
) -> tuple[NodeRecord, ...]:
    """Pick the rows of the named fleets, archived ones included.

    Args:
        records: Every ``Nodes`` row.
        names: The fleets to pick.
        defined: The fleets ``fleets.yaml`` defines: known, though no row
            may name them.

    Returns:
        The rows whose fleet is one of ``names``, in the order given.

    Raises:
        SettingsError: If a name is neither defined nor any row's fleet
            (exit code 2), naming the fleets that are.
    """
    rows = tuple(records)
    known = {*defined, *(row.fleet for row in rows if row.fleet)}
    for name in names:
        if name not in known:
            # A cell that is no fleet name cannot be asked for, so it is no suggestion.
            choices = ", ".join(sorted(fleet for fleet in known if fleet_problem(fleet) is None))
            raise SettingsError(
                f"There is no fleet {name!r}.",
                hint=(
                    f"Known fleets: {choices}."
                    if choices
                    else "No fleet is defined, and no node is in one (see `mesh fleet`)."
                ),
            )
    return tuple(row for row in rows if row.fleet in names)

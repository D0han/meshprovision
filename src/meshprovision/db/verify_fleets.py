"""Check the ``Nodes`` sheet's fleets against the operator's ``fleets.yaml``.

Part of ``mesh db verify``, beside :mod:`meshprovision.db.verify`. Every
finding is a warning: the database is usable, but a command that needs the
fleet's settings is not going to do what the row suggests.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from meshprovision.db.schema import ManagementMode
from meshprovision.db.verify import DbProblem, DbProblemKind, ProblemSeverity
from meshprovision.fleet import fleet_problem

if TYPE_CHECKING:
    from pathlib import Path

    from meshprovision.config.fleets import Fleets
    from meshprovision.db.node_record import NodeRecord
    from meshprovision.db.nodes import NodeRepository

__all__ = ["check_fleets", "fleets_unavailable"]


def fleets_unavailable() -> DbProblem:
    """Say that the fleets were not checked because the file did not load.

    Returns:
        The problem. It does not repeat the error, which the caller prints.
    """
    return DbProblem(
        kind=DbProblemKind.FLEETS_UNAVAILABLE,
        severity=ProblemSeverity.WARNING,
        message="Fleet cross-check skipped: the fleets file failed to load.",
    )


def _file_missing(records: list[NodeRecord], expected: Path) -> DbProblem:
    """Say that these rows have a fleet, and no file says what it is."""
    return DbProblem(
        kind=DbProblemKind.FLEETS_FILE_MISSING,
        severity=ProblemSeverity.WARNING,
        message=(
            f"{len(records)} active node(s) have a fleet, but there is no {expected} to say what "
            "it is, so `mesh provision` refuses them: restore the file (or check "
            "--template-path), or take them out with `mesh fleet set NODE --no-fleet`."
        ),
        sheet="Nodes",
        ref=",".join(sorted(record.node_id for record in records)),
    )


def check_fleets(
    nodes: NodeRepository, fleets: Fleets | None, *, expected: Path
) -> list[DbProblem]:
    """Find active rows that do not fit the fleets file.

    Args:
        nodes: The already-open node repository.
        fleets: The fleets, or ``None`` when there is no file.
        expected: Where the fleets file is looked for.

    Returns:
        Without a file, one problem for all rows with a fleet. With one, a
        problem per fleet the file does not define, then one per node
        ``mesh provision`` manages in a fleet the file says it does not.
        Text that is no fleet name is left to ``unrecognized_value``.
    """
    active = [record for record in nodes.all() if record.fleet and not record.is_archived]
    if fleets is None:
        return [_file_missing(active, expected)] if active else []
    unknown: dict[str, list[str]] = {}
    for record in active:
        if record.fleet not in fleets.rules and fleet_problem(record.fleet) is None:
            unknown.setdefault(record.fleet, []).append(record.node_id)
    problems = [
        DbProblem(
            kind=DbProblemKind.UNKNOWN_FLEET,
            severity=ProblemSeverity.WARNING,
            message=(
                f"fleet {name!r} is not in {fleets.path}: add it there, or move the node(s) "
                "with `mesh fleet set`."
            ),
            sheet="Nodes",
            ref=",".join(sorted(ids)),
        )
        for name, ids in sorted(unknown.items())
    ]
    for record in active:
        rules = fleets.rules.get(record.fleet)
        if rules is None or rules.manage or record.management is not ManagementMode.TEMPLATE:
            continue
        problems.append(
            DbProblem(
                kind=DbProblemKind.MANAGED_IN_UNMANAGED_FLEET,
                severity=ProblemSeverity.WARNING,
                message=(
                    f"management is template, but {fleets.path} says manage: false for fleet "
                    f"{record.fleet!r}: move the node to another fleet with `mesh fleet set`, "
                    "or change its management cell to observed."
                ),
                sheet="Nodes",
                ref=record.node_id,
            )
        )
    return problems

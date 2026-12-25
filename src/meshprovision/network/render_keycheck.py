"""Text and JSON of the mesh key check, health's fleet key summary and the renumber hints. Pure.

Keys are named by their digests only: the usual 8-digit
:func:`~meshprovision.network.keys.short_digest` in text, the stored
16-digit digest in JSON; nothing here takes key bytes. Node ids and region
names come from a third-party store and are passed through
:func:`~meshprovision.termsafe.terminal_safe`.

This module imports nothing that reads files or the network (no
``httpx``, ``pathlib``, :mod:`meshprovision.cache` or
:mod:`meshprovision.db`); ``tests/unit/test_import_contracts.py`` holds it
to that.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from rich.text import Text

from meshprovision.network.freshness import RegionAge, age_text
from meshprovision.network.keycheck import FleetKeySummary, KeyMove, MeshKeyCheck, MeshVerdict
from meshprovision.network.keys import short_digest
from meshprovision.network.render_common import iso, time_text
from meshprovision.termsafe import terminal_safe

__all__ = [
    "COVERAGE_CAVEAT",
    "MOVE_HINTS_SHOWN",
    "fleet_summary_json",
    "fleet_summary_line",
    "move_command",
    "move_hint",
    "move_json",
    "move_lines",
    "preflight_json",
    "stale_note",
    "verdict_text",
]

COVERAGE_CAVEAT: Final[str] = (
    "Only default-channel NodeInfo is visible; no finding is not proof of clean."
)
"""Said with every result that found nothing: the mesh shows only some keys."""

_NAMED: Final[int] = 3
"""Other ids named in one line; ``--json`` lists all."""

_PREFIX: Final[str] = "Mesh key check: "
_SEE: Final[str] = "See `mesh network keys`."


def _ids(nodes: Sequence[str]) -> str:
    """Name up to :data:`_NAMED` ids and count the rest."""
    named = ", ".join(terminal_safe(node) for node in nodes[:_NAMED])
    rest = len(nodes) - _NAMED
    return f"{named} and {rest} more" if rest > 0 else named


def _ages(ages: Sequence[RegionAge], *, now: float) -> str:
    """Say how old each region's data is, for example ``PL data 2 days old``."""
    return ", ".join(
        f"{terminal_safe(age.region)} data {age_text(age.fetched_at, now=now)}" for age in ages
    )


def verdict_text(check: MeshKeyCheck, *, now: float) -> str:
    """Describe a pre-flight verdict in one terminal-safe line.

    Args:
        check: The verdict.
        now: The current time, epoch seconds (for the data's age).

    Returns:
        The line, naming the key by its 8-digit digest.
    """
    key = short_digest(check.digest)
    count = len(check.others)
    first, last = time_text(check.first), time_text(check.last)
    verdict = check.verdict
    if verdict is MeshVerdict.NO_DATA:
        text = (
            "no stored key data for our regions; the key was NOT checked against the mesh "
            "(`mesh network keys` fetches it)."
        )
    elif verdict is MeshVerdict.NOT_SEEN:
        regions = ", ".join(terminal_safe(age.region) for age in check.ages) or "no region"
        text = (
            f"{key} is advertised by no other id in {regions} "
            f"({_ages(check.ages, now=now)}). {COVERAGE_CAVEAT}"
        )
    elif verdict is MeshVerdict.CLONE:
        text = (
            f"{key} is advertised by {count} other id(s) heard at the same time or still on "
            f"the air: {_ids(check.others)} (first {first}, last {last}). CVE-2025-52464; "
            f"anyone can also replay a public key, so compare fingerprints. {_SEE}"
        )
    elif verdict is MeshVerdict.MIGRATION:
        text = (
            f"{key} was advertised by {_ids(check.others)} until {last}, before this device's "
            "key-derived id was first heard: its id before the move to firmware 2.8."
        )
    elif verdict is MeshVerdict.AMBIGUOUS:
        text = (
            f"{key} is advertised by {_ids(check.others)} (still heard, last {last}) and this "
            "device's key-derived id was not heard: it may be this device before its "
            f"firmware 2.8 upgrade; otherwise it is a clone. {_SEE}"
        )
    else:
        text = (
            f"{key} was advertised by {count} other id(s): {_ids(check.others)}, last heard "
            f"{last}, never at the same time as another: a restored backup or a re-flashed "
            f"node; if neither, treat it as a clone. {_SEE}"
        )
    if check.fleet_others:
        text += (
            f" Our node(s) {_ids(check.fleet_others)} also advertise it "
            "(the database checks cover them)."
        )
    return _PREFIX + text


def _data_as_of(ages: Sequence[RegionAge]) -> dict[str, str | None]:
    """Map each region to its data's ISO time (``None``: never fetched)."""
    return {terminal_safe(age.region): iso(age.fetched_at) for age in ages}


def _stale(ages: Sequence[RegionAge]) -> list[str]:
    """List the stale regions."""
    return [terminal_safe(age.region) for age in ages if age.stale]


def preflight_json(check: MeshKeyCheck, notes: Sequence[str]) -> dict[str, object]:
    """Render a pre-flight check as a JSON-serializable mapping.

    Args:
        check: The verdict.
        notes: The key data's notes.

    Returns:
        ``{"verdict", "severity", "key", "others", "fleet_others",
        "first_heard", "last_heard", "regions", "data_as_of",
        "stale_regions", "notes"}``; ``key`` is the 16-digit digest.
    """
    return {
        "verdict": check.verdict.value,
        "severity": None if check.severity is None else check.severity.value,
        "key": check.digest,
        "others": list(check.others),
        "fleet_others": list(check.fleet_others),
        "first_heard": iso(check.first),
        "last_heard": iso(check.last),
        "regions": list(check.regions),
        "data_as_of": _data_as_of(check.ages),
        "stale_regions": _stale(check.ages),
        "notes": list(notes),
    }


def stale_note(region: str, fetched_at: float | None, why: str, *, now: float) -> str:
    """Say that a region's key data is stale, and why it was not fetched.

    Args:
        region: The region.
        fetched_at: Its last fetch, ``None`` when never fetched.
        why: Why it was not fetched, for example ``fetch failed``.
        now: The current time, epoch seconds.

    Returns:
        For example ``PL key data is 9 days old (fetch failed); a clone heard
        since then is not seen``.
    """
    return (
        f"{terminal_safe(region)} key data is {age_text(fetched_at, now=now)} "
        f"({terminal_safe(why)}); a clone heard since then is not seen"
    )


def fleet_summary_line(summary: FleetKeySummary, *, now: float) -> Text:
    """Render health's one-line fleet key summary.

    Args:
        summary: The summary.
        now: The current time, epoch seconds.

    Returns:
        The line, red when a fleet finding is critical.
    """
    if not summary.checked:
        return Text(f"Keys: not checked (no stored key data). {_SEE}")
    ages = _ages(summary.ages, now=now)
    text = (
        f"Keys: {summary.our_key_elsewhere} of our keys advertised by another id, "
        f"{summary.clones_with_ours} clone(s) with our nodes, "
        f"{summary.other_key_on_ours} of our ids with another key "
        f"({summary.critical} critical)" + (f"; {ages}" if ages else "") + f". {_SEE}"
    )
    return Text(text, style="bold red" if summary.critical else "")


def fleet_summary_json(
    summary: FleetKeySummary,
    notes: Sequence[str],
    names: Mapping[str, str | None] | None = None,
    *,
    options: str = "",
) -> dict[str, object]:
    """Render health's fleet key summary as a JSON-serializable mapping.

    Args:
        summary: The summary.
        notes: The key data's notes.
        names: Our nodes' short names by hex id, for the renumber hints.
        options: The global ``mesh`` options the hints' commands repeat.

    Returns:
        The counts, every fleet finding (keys as 16-digit digests), each
        region's data time, the stale regions, the coverage caveat, the
        notes and the renumber hints (see :func:`move_json`).
    """
    known = names or {}
    return {
        "checked": summary.checked,
        "our_key_elsewhere": summary.our_key_elsewhere,
        "clones_with_ours": summary.clones_with_ours,
        "other_key_on_ours": summary.other_key_on_ours,
        "critical": summary.critical,
        "findings": [
            {
                "kind": f.kind.value,
                "severity": f.severity.value,
                "key": f.digest,
                "nodes": list(f.nodes),
            }
            for f in summary.findings
        ],
        "data_as_of": _data_as_of(summary.ages),
        "stale_regions": _stale(summary.ages),
        "note": COVERAGE_CAVEAT,
        "notes": list(notes),
        "renumber": [
            move_json(move, known.get(move.old), options=options) for move in summary.moves
        ],
    }


def move_command(move: KeyMove, options: str = "") -> str:
    """Return the command that moves a renumbered node's row.

    Args:
        move: The move.
        options: The global ``mesh`` options to repeat (the run's
            ``--db-path`` and the like), ``""`` for none.

    Returns:
        ``mesh db renumber OLD``: the new id is the one derived from the
        row's recorded key, the same as the one heard.
    """
    return _mesh(f"db renumber {terminal_safe(move.old)}", options)


def _mesh(arguments: str, options: str) -> str:
    """Spell a ``mesh`` command with the global options given (terminal-safe)."""
    return f"mesh {terminal_safe(options)} {arguments}" if options else f"mesh {arguments}"


def move_hint(
    move: KeyMove, name: str | None, heard: str | None = None, *, options: str = ""
) -> str:
    """Say in one line that one of our nodes came back under its key-derived id.

    Args:
        move: The move.
        name: Our node's short name, when it has one.
        heard: When and where the new id was heard, said in brackets
            when given (``mesh db renumber``'s list).
        options: The global ``mesh`` options the command repeats (see
            :func:`move_command`).

    Returns:
        For example ``!cfa44f18 D0h4: now !08513d05 on firmware 2.8; run
        `mesh db renumber cfa44f18```; for an unconfirmed move, ``may now
        be`` and a reminder that a clone looks the same; for a move
        ``mesh db renumber`` would refuse, why instead of the command.
    """
    who = f"!{terminal_safe(move.old)}" + (f" {terminal_safe(name)}" if name else "")
    new = f"!{terminal_safe(move.new)}"
    when = "" if heard is None else f" ({heard})"
    if move.refused is not None:
        return (
            f"{who}: heard as {new} on firmware 2.8{when}, but a renumber is refused: "
            f"{terminal_safe(move.refused)}"
        )
    if move.confirmed:
        return f"{who}: now {new} on firmware 2.8; run `{move_command(move, options)}`{when}"
    return (
        f"{who}: may now be {new} on firmware 2.8 (its old id was not heard in the week "
        f"before {new} was, which a clone looks like too: check the device); "
        f"run `{move_command(move, options)}`{when}"
    )


def move_json(move: KeyMove, name: str | None, *, options: str = "") -> dict[str, object]:
    """Render a move for ``--json``.

    Args:
        move: The move.
        name: Our node's short name, when it has one.
        options: The global ``mesh`` options ``command`` repeats, as the
            text's line does (see :func:`move_command`).

    Returns:
        ``old``, ``new``, ``short_name``, ``confirmed``, ``last_heard``
        (ISO-8601 UTC), ``regions``, ``command`` and ``refused`` (why
        ``command`` would be refused, else ``None``).
    """
    return {
        "old": move.old,
        "new": move.new,
        "short_name": name or None,
        "confirmed": move.confirmed,
        "last_heard": iso(move.last_heard),
        "regions": list(move.regions),
        "command": move_command(move, options),
        "refused": move.refused,
    }


MOVE_HINTS_SHOWN: Final[int] = 3
"""The most renumber hints a report names below its table; the rest are counted."""


def move_lines(
    moves: Sequence[KeyMove], names: Mapping[str, str | None], *, options: str = ""
) -> tuple[str, ...]:
    """Render a report's renumber hints, at most :data:`MOVE_HINTS_SHOWN` of them.

    Args:
        moves: The moves, in order; the confirmed ones are named first.
        names: Our nodes' short names, by hex id.
        options: The global ``mesh`` options every command repeats (see
            :func:`move_command`).

    Returns:
        One :func:`move_hint` line per move, then, when there are more,
        how many more (some possibly clones, when any of those is not
        confirmed) and where to see them.
    """
    ordered = sorted(moves, key=lambda move: not move.confirmed)
    shown, hidden = ordered[:MOVE_HINTS_SHOWN], ordered[MOVE_HINTS_SHOWN:]
    lines = tuple(move_hint(move, names.get(move.old), options=options) for move in shown)
    if not hidden:
        return lines
    doubt = "" if all(move.confirmed for move in hidden) else ", some possibly clones"
    return (
        *lines,
        f"{len(hidden)} more node(s) on their firmware 2.8 id{doubt}: "
        f"`{_mesh('db renumber', options)}` lists them",
    )

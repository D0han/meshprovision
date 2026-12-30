"""Warns when a firmware image is older than what the node that gets it runs.

For ``!seed`` and ``!install``. Never a refusal: going back to an older version can be wanted,
and what mesh knows of the two versions can be out of date.

Pure: nothing here talks to a device, reads a file or reads the clock.
"""

from __future__ import annotations

from typing import Final

from meshprovision.dm.versions import VersionOrder, compare_versions
from meshprovision.remote.plan_types import DmNoteCode, Finding, KnownVersion, VersionSource

__all__ = ["install_version_findings", "record_hint", "seed_version_findings"]

_MINUTE: Final[int] = 60
_HOUR: Final[int] = 60 * _MINUTE
_DAY: Final[int] = 24 * _HOUR

_SOURCES: Final[dict[VersionSource, str]] = {
    VersionSource.DATABASE: "the database",
    VersionSource.VER: "its answer to !ver",
    VersionSource.OTA: "its answer to !ota",
}


def _age(at: float | None, now: float) -> str:
    if at is None:
        return "no date"
    seconds = int(now - at)
    if seconds < 0:
        return "dated in the future"
    for size, unit in ((_DAY, "d"), (_HOUR, "h"), (_MINUTE, "min")):
        if seconds >= size:
            return f"{seconds // size} {unit} ago"
    return "less than a minute ago"


def _by(known: KnownVersion, now: float) -> str:
    """Say where a version comes from and how old that is."""
    is_row = known.source is VersionSource.DATABASE
    updated = "updated " if is_row and known.at is not None else ""
    return f"{_SOURCES[known.source]}, {updated}{_age(known.at, now)}"


def _held(holder: str, holds: KnownVersion, now: float) -> str:
    assumed = f"taken to be what {holder} runs, by " if holds.is_assumed else ""
    return f"the image {holder} holds is {holds.version} ({assumed}{_by(holds, now)})"


def _compared(
    holder: str, holds: KnownVersion, runner: str, runs: KnownVersion, now: float
) -> Finding | None:
    """Judge two versions that are both known; ``None`` for an update."""
    held, now_runs = _held(holder, holds, now), f"{runs.version} ({_by(runs, now)})"
    order = compare_versions(holds.version, runs.version)
    if order is VersionOrder.OLDER:
        message = f"this is a downgrade: {held}, older than what {runner} runs now, {now_runs}."
        message += _doubt(runner, runs, now)
        return Finding(DmNoteCode.IMAGE_OLDER, message)
    if order is VersionOrder.EQUAL:
        message = f"same version, nothing to gain: {held}, and {runner} runs {now_runs}."
        message += _doubt(runner, runs, now)
        return Finding(DmNoteCode.IMAGE_SAME, message)
    if order is VersionOrder.UNKNOWN:
        message = (
            f"mesh cannot tell whether this is a downgrade: {held}, and {runner} runs "
            f"{now_runs}, which do not say which one is newer; {record_hint(runner)}."
        )
        return Finding(DmNoteCode.IMAGE_AGE_UNKNOWN, message)
    return _compared_with_doubt(holder, holds, runner, runs, now)


def _compared_with_doubt(
    holder: str, holds: KnownVersion, runner: str, runs: KnownVersion, now: float
) -> Finding | None:
    """Judge an update by the image the receiver may run by now instead; ``None`` without one."""
    other = runs.disputed_by
    if other is None:
        return None
    order = compare_versions(holds.version, other.version)
    if order not in (VersionOrder.OLDER, VersionOrder.EQUAL):
        return None
    is_older = order is VersionOrder.OLDER
    what = "a downgrade" if is_older else "the same version, with nothing to gain"
    message = (
        f"this may be {what}: {_held(holder, holds, now)}, and {runner} runs {runs.version} "
        f"({_by(runs, now)})."
    )
    code = DmNoteCode.IMAGE_OLDER if is_older else DmNoteCode.IMAGE_SAME
    return Finding(code, message + _doubt(runner, runs, now))


def _doubt(runner: str, runs: KnownVersion, now: float) -> str:
    """Say that a later answer names another version than the one gone by; blank without one."""
    other = runs.disputed_by
    if other is None:
        return ""
    return (
        f" The sources disagree: {_by(other, now)}, says that {runner} installed {other.version}. "
        "A new answer to !ver tells what it runs."
    )


def record_hint(node: str) -> str:
    """Say how to record what a node runs.

    Args:
        node: The node's ``!hex`` label.

    Returns:
        The end of a sentence.
    """
    return (
        f"record it first with `mesh dm import {node.removeprefix('!')} ver FILE`, from "
        "an answer you got in the phone app, or with `mesh adopt`"
    )


def seed_version_findings(
    sender: str,
    target: str,
    gateway: str,
    holds: KnownVersion | None,
    runs: KnownVersion | None,
    now: float,
) -> tuple[Finding, ...]:
    """Compare the image a node holds with what the node that is to receive it runs.

    Args:
        sender: The ``!hex`` label of the node that holds the image.
        target: The label of the one that is to receive it.
        gateway: The gateway's label.
        holds: The image, ``None`` when nobody looked.
        runs: What the target runs, ``None`` when nobody looked.
        now: The time, in Unix seconds.

    Returns:
        One note, or none when the image is newer.
    """
    if holds is None or runs is None:
        return ()
    if not runs.version:
        what = f"what {target} runs is not known; {record_hint(target)}."
    elif not holds.version:
        said = f", as {_by(holds, now)}, says {holds.state}" if holds.state else ""
        ids = sender.removeprefix("!"), gateway.removeprefix("!")
        what = (
            f"which image {sender} can send is not known{said}. To learn it: `mesh dm ask "
            f"{ids[0]} ota --gateway {ids[1]} --transmit`, with the options that reach the gateway."
        )
    else:
        finding = _compared(sender, holds, target, runs, now)
        return () if finding is None else (finding,)
    message = f"mesh cannot tell whether this is a downgrade: {what}"
    return (Finding(DmNoteCode.IMAGE_AGE_UNKNOWN, message),)


def install_version_findings(
    node: str, gateway: str, holds: KnownVersion, runs: KnownVersion | None, now: float
) -> tuple[Finding, ...]:
    """Compare the image that waits on a node with what the node runs.

    Args:
        node: The node's ``!hex`` label.
        gateway: The gateway's label.
        holds: The image that waits.
        runs: What the node runs, ``None`` when nobody looked.
        now: The time, in Unix seconds.

    Returns:
        One note, or none when the image is newer.
    """
    return seed_version_findings(node, node, gateway, holds, runs, now)

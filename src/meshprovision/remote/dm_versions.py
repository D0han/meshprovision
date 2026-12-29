"""Warns when a firmware image is older than what the node that gets it runs.

For ``!seed`` and ``!install``. Never a refusal: going back to an older version can be wanted,
and what mesh knows of the two versions can be out of date.

Pure: nothing here talks to a device, reads a file or reads the clock.
"""

from __future__ import annotations

from typing import Final

from meshprovision.dm.versions import VersionOrder, compare_versions
from meshprovision.remote.plan_types import DmNoteCode, Finding, KnownVersion, VersionSource

__all__ = ["install_version_findings", "seed_version_findings"]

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
        return Finding(DmNoteCode.IMAGE_OLDER, message)
    if order is VersionOrder.EQUAL:
        message = f"same version, nothing to gain: {held}, and {runner} runs {now_runs}."
        return Finding(DmNoteCode.IMAGE_SAME, message)
    if order is VersionOrder.UNKNOWN:
        message = (
            f"mesh cannot tell whether this is a downgrade: {held}, and {runner} runs "
            f"{now_runs}, which do not say which one is newer."
        )
        return Finding(DmNoteCode.IMAGE_AGE_UNKNOWN, message)
    return None


def _ask(node: str, command: str, gateway: str) -> str:
    """Say how to learn a version from the node; a gateway cannot ask itself."""
    ids = node.removeprefix("!"), gateway.removeprefix("!")
    if node == gateway:
        return f"To learn it, connect {node}, which is the gateway, and run `mesh adopt`."
    return f"To learn it: `mesh dm ask {ids[0]} {command} --gateway {ids[1]} --transmit" + (
        " --record`." if command == "ver" else "`."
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
        what = f"what {target} runs is not known. {_ask(target, 'ver', gateway)}"
    elif not holds.version:
        said = f", as {_by(holds, now)}, says {holds.state}" if holds.state else ""
        what = f"which image {sender} can send is not known{said}. {_ask(sender, 'ota', gateway)}"
    else:
        finding = _compared(sender, holds, target, runs, now)
        if finding is not None and finding.code is DmNoteCode.IMAGE_AGE_UNKNOWN:
            message = f"{finding.message} {_ask(target, 'ver', gateway)}"
            finding = Finding(finding.code, message)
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

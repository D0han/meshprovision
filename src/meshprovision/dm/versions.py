"""Which of two firmware versions is the older one.

The one place where ``mesh dm seed``, ``mesh dm install`` and ``mesh next`` compare what a node
holds with what a node runs. Pure: no I/O and no clock.
"""

from __future__ import annotations

from enum import StrEnum

from meshprovision.firmware import fork_build_time, parse_firmware_version

__all__ = ["VersionOrder", "compare_versions"]


class VersionOrder(StrEnum):
    """How a version relates to another one."""

    OLDER = "older"
    EQUAL = "equal"
    NEWER = "newer"
    UNKNOWN = "unknown"


def compare_versions(version: str, other: str) -> VersionOrder:
    """Tell whether ``version`` is older or newer than ``other``.

    Two builds of the nightly fork (``"2.8.4.2612281054"``) are ordered by their fourth part,
    the commit time, as ``mesh fleet firmware`` does it. Any other two are ordered by their
    first three parts. When those are the same, the rest is a hash or missing and tells nothing.

    Args:
        version: The version in question.
        other: The one to compare it with.

    Returns:
        ``UNKNOWN`` also for text that is no version, blank included. No text makes it raise.
    """
    built, other_built = fork_build_time(version), fork_build_time(other)
    if built is not None and other_built is not None:
        return _order((built.timestamp(),), (other_built.timestamp(),))
    parts, other_parts = parse_firmware_version(version), parse_firmware_version(other)
    if parts is None or other_parts is None:
        return VersionOrder.UNKNOWN
    if parts == other_parts and _bare(version) != _bare(other):
        return VersionOrder.UNKNOWN
    return _order(parts, other_parts)


def _bare(version: str) -> str:
    return version.strip().removeprefix("v")


def _order(mine: tuple[float, ...], theirs: tuple[float, ...]) -> VersionOrder:
    if mine == theirs:
        return VersionOrder.EQUAL
    return VersionOrder.OLDER if mine < theirs else VersionOrder.NEWER

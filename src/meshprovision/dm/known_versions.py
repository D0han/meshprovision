"""What firmware a node runs, and which image it holds, by its row and its stored answers.

Pure: the caller reads the database and the reply store. ``mesh dm seed``, ``mesh dm install``
and ``mesh next`` all go by this.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import datetime
from typing import TYPE_CHECKING, Final

from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.versions import VersionOrder, compare_versions
from meshprovision.remote.plan_types import KnownVersion, VersionSource

if TYPE_CHECKING:
    from meshprovision.dm.store import StoredReply

__all__ = ["held_version", "running_version"]

_VER_PARSER_PREFIX: Final[str] = f"{DmCommand.VER}/"
_CAN_BE_SENT: Final[frozenset[str]] = frozenset({"ready", "installed"})
"""The states of an image that a node can send on (the fork's answer ``NO IMAGE to seed``)."""


def running_version(
    replies: Sequence[StoredReply], recorded: str, updated: datetime | None
) -> KnownVersion:
    """Return what a node runs, by the newer of its row and its own answers.

    Its row and ``FW`` in an answer to ``!ver`` tell what runs, and the newest of them ends what
    was said before. ``installed`` tells the state of the image the node holds, which can stay
    when the node is updated in another way. So it counts only when it is not older than what the
    node is otherwise known to run; else it is kept beside that, as a doubt.

    Args:
        replies: Its stored replies, the oldest first, without those dated in the future.
        recorded: The firmware version in its row, or ``""``.
        updated: From when that is: when its row was last updated, or when what mesh recorded
            in it since was so. ``None`` when that is not known.

    Returns:
        The version, blank when nothing says it.
    """
    at = None if updated is None else updated.timestamp()
    runs = KnownVersion(recorded.strip(), VersionSource.DATABASE, at)
    has_row = bool(runs.version)
    installed: list[KnownVersion] = []
    for reply in replies:
        if has_row and updated is not None and reply.stored_at <= updated:
            continue
        parsed = parse_reply(reply.command, reply.parts)
        stored_at, source = reply.stored_at.timestamp(), _source(parsed.parser)
        if said := parsed.fields.get("firmware_version"):
            runs, installed = KnownVersion(str(said), source, stored_at), []
        elif parsed.fields.get("ota_state") == "installed":
            version = str(parsed.fields.get("ota_version", ""))
            installed.append(KnownVersion(version, source, stored_at))
    for image in installed:
        if compare_versions(image.version, runs.version) is VersionOrder.OLDER:
            runs = dataclasses.replace(runs, disputed_by=image)
        else:
            runs = image
    return runs


def held_version(
    replies: Sequence[StoredReply], recorded: str, updated: datetime | None
) -> KnownVersion:
    """Return the version of the image a node can send on, by its newest answer that names one.

    Args:
        replies: As for :func:`running_version`.
        recorded: As there.
        updated: As there.

    Returns:
        Without such an answer what the node runs, marked as assumed. When the answer says that
        it has no whole image, the version is blank and the state says why.
    """
    for reply in reversed(replies):
        parsed = parse_reply(reply.command, reply.parts)
        state = str(parsed.fields.get("ota_state", ""))
        if not state:
            continue
        version = str(parsed.fields.get("ota_version", "")) if state in _CAN_BE_SENT else ""
        if version and not parsed.fields.get("ota_seedable"):
            version, state = "", f"{state}, but not that it can send it"
        at = reply.stored_at.timestamp()
        return KnownVersion(version, _source(parsed.parser), at, state=state)
    runs = running_version(replies, recorded, updated)
    return KnownVersion(runs.version, runs.source, runs.at, is_assumed=True)


def _source(parser: str | None) -> VersionSource:
    is_ver = (parser or "").startswith(_VER_PARSER_PREFIX)
    return VersionSource.VER if is_ver else VersionSource.OTA

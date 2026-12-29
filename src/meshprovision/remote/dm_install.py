"""The offline rules of ``!install``: may a node install the image it received.

``!install`` makes a node of the nightly fork reboot into the image it holds. A failed one may
need somebody to go there, so mesh sends it only for a complete copy that the node itself
reported a short while ago, and not twice in a row. The rules of every command
(:mod:`~meshprovision.remote.dm_plan`) apply too.

Pure: nothing here talks to a device, reads a file or reads the clock. Every constant ends
with its class in brackets.
"""

from __future__ import annotations

from typing import Final

from meshprovision.remote.dm_versions import install_version_findings
from meshprovision.remote.plan_types import (
    DmNoteCode,
    DmRefusalCode,
    Finding,
    InstallFacts,
    InstallNote,
    KnownVersion,
    OtaReply,
    VersionSource,
)

__all__ = ["INSTALL_GAP_SECONDS", "OTA_REPLY_SECONDS", "ago", "install_findings"]

OTA_REPLY_SECONDS: Final[int] = 3600
"""How old the answer to ``!ota`` may be that an install relies on. [policy]"""

INSTALL_GAP_SECONDS: Final[int] = 600
"""The least time between two installs on one node. [policy: a node was back 30 s after one, and
a second ``!install`` must not hit it while it starts, or while the first one is looked into]"""

_READY: Final[str] = "ready"
_NOTES_FILE: Final[str] = "dm/installs.json in the cache directory"
_MINUTE: Final[int] = 60


def ago(seconds: float) -> str:
    """Say how long ago something was.

    Args:
        seconds: Its age, 0 or more.
    """
    minutes = int(seconds) // _MINUTE
    return f"{minutes} min ago" if minutes else "less than a minute ago"


def _reply_finding(node: str, ask: str, facts: InstallFacts, now: float) -> Finding | None:
    """Refuse without a recent answer to ``!ota`` that says a complete copy waits."""
    reply, later = facts.reply, facts.later
    contradicts = later is not None and later.state != _READY
    ahead = [r for r in (reply, later if contradicts else None) if r and r.stored_at > now]
    if reply is None:
        why = f"no answer of {node} to !ota is stored"
    elif facts.confirmed_id and reply.id != facts.confirmed_id:
        why = f"{node} answered !ota again since you were shown its answer"
    elif ahead:
        # Asking again does not help: this one stays the newest until its date has passed.
        why = (
            f"the last stored answer of {node} is dated in the future (was the clock set back?): "
            f"delete dm/replies/{ahead[0].id}.json in the cache directory first"
        )
    elif any(note.node == node and note.asked_at >= reply.stored_at for note in facts.notes or ()):
        why = f"{node} was asked to install since its last stored answer to !ota"
    elif facts.declined:
        why = (
            f"{node} declined to install since its last stored answer to !ota "
            f"({facts.declined.replace('_', ' ')})"
        )
    elif now - reply.stored_at > OTA_REPLY_SECONDS:
        why = (
            f"the last stored answer of {node} to !ota came {ago(now - reply.stored_at)}, and "
            f"mesh goes by one of the last {OTA_REPLY_SECONDS // _MINUTE} minutes only"
        )
    elif contradicts and later is not None:
        return _state_finding(node, ask, later, asked="!ver")
    else:
        return _state_finding(node, ask, reply, asked="!ota")
    message = f"{why}, so whether an image waits to be installed is unknown; {ask}."
    return Finding(DmRefusalCode.NO_FRESH_OTA_REPLY, message)


def _state_finding(node: str, ask: str, reply: OtaReply, *, asked: str) -> Finding | None:
    if reply.state == _READY and 0 < reply.total == reply.done:
        return None
    if not reply.state:
        why = f"mesh cannot read a state in the last answer of {node} to {asked}"
    elif reply.state != _READY:
        why = (
            f"{node} says {reply.state}{f' for {reply.version}' if reply.version else ''} in its "
            f"last answer to {asked}, so no image waits to be installed"
        )
    else:
        why = f"{node} holds only {reply.done} of the {reply.total} parts of {reply.version}"
    message = f"{why}. If that has changed since, {ask}."
    return Finding(DmRefusalCode.NOT_READY_TO_INSTALL, message)


def _gap_finding(node: str, notes: tuple[InstallNote, ...] | None, now: float) -> Finding | None:
    """Refuse a second install shortly after the first; a note from the future counts too."""
    if notes is None:
        message = (
            f"the notes of installs ({_NOTES_FILE}) cannot be read, so whether {node} is "
            f"installing is unknown; delete the file if no install was sent in the last "
            f"{INSTALL_GAP_SECONDS // _MINUTE} minutes."
        )
        return Finding(DmRefusalCode.INSTALL_RECENT, message)
    asked = [note.asked_at for note in notes if note.node == node]
    if not asked or now - max(asked) >= INSTALL_GAP_SECONDS:
        return None
    if max(asked) > now:
        when = f"at a time in the future, by {_NOTES_FILE} (was the clock set back?)"
    else:
        when = ago(now - max(asked))
    message = (
        f"{node} was asked to install an image {when}, and mesh waits "
        f"{INSTALL_GAP_SECONDS // _MINUTE} minutes before it asks again. See first what it runs, "
        "with `mesh dm ask`."
    )
    return Finding(DmRefusalCode.INSTALL_RECENT, message)


def _reboot_note(node: str, reply: OtaReply, now: float) -> Finding:
    return Finding(
        DmNoteCode.INSTALL_REBOOTS,
        f"{node} holds a complete copy of {reply.version}, by its answer to !ota stored "
        f"{ago(now - reply.stored_at)}. !install makes it install that and reboots it: it cannot "
        "be reached for about a minute. If the install fails, the node may stay silent until "
        "somebody goes there with a USB cable. This is a documented exception to the rule that "
        "firmware updates are a site visit.",
    )


def install_findings(
    node: str, gateway: str, facts: InstallFacts, now: float
) -> tuple[Finding, ...]:
    """Judge an install by what the node last said of its copy, and by the last install.

    Args:
        node: The node's ``!hex`` label.
        gateway: The gateway's label.
        facts: The node's last answer to ``!ota``, and the installs noted.
        now: The time, in Unix seconds.

    Returns:
        The refusals and notes, in no particular order.
    """
    ids = node.removeprefix("!"), gateway.removeprefix("!")
    ask = (
        f"ask it with `mesh dm ask {ids[0]} ota --gateway {ids[1]} --transmit` and the options "
        "that reach the gateway"
    )
    first = _reply_finding(node, ask, facts, now)
    versions: tuple[Finding, ...] = ()
    if first is None and (reply := facts.reply) is not None:
        first = _reboot_note(node, reply, now)
        waits = KnownVersion(reply.version, VersionSource.OTA, reply.stored_at, reply.state)
        versions = install_version_findings(node, gateway, waits, facts.runs, now)
    return tuple(
        f for f in (*versions, first, _gap_finding(node, facts.notes, now)) if f is not None
    )

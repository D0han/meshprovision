"""What it may mean that nothing came back for a request of a probe: once for each node.

A node that confirmed or answered any request is in reach. Of one that did not, the node list of
the gateway may say when it was last heard; only a recent time says something about now.

Pure: no I/O and no clock.
"""

from __future__ import annotations

from typing import Final

from meshprovision.dm.estimate import span_text
from meshprovision.learn.decide import FUTURE_SLACK
from meshprovision.probe.collect import Ignored, Outcome, ProbeReply, ProbeResult

__all__ = ["RECENT_SECONDS", "silence_text"]

RECENT_SECONDS: Final[int] = 2 * 3600
"""How long ago the gateway may have heard a node that is probably still in range. [policy: the
firmware counts a node as online for the same time]"""

_NO_ANSWER_OF_ITS_OWN: Final[frozenset[str]] = frozenset({Ignored.OTHER_NODE, Ignored.REPEATED})
"""Ignored packets that are no sign of an answer to a silent request."""


def silence_text(
    name: str, result: ProbeResult, *, is_link_lost: bool, heard_ago: float | None, scan: str
) -> str:
    """Say why nothing may have come back, ``""`` when there is nothing to explain.

    Nothing is said either when a packet came that could not be used: the count of those is shown,
    and it is not proven to be the node's.

    Args:
        name: What to call the node.
        result: What the probe found out.
        is_link_lost: Whether the connection to the gateway was lost or made again meanwhile.
        heard_ago: How many seconds before it was asked the gateway had heard the node by radio,
            ``None`` when it does not say.
        scan: The command line that shows the gateway's node list.
    """
    replies = result.replies
    if any(reply.outcome is Outcome.OTHER_KEY for reply in replies):
        return ""  # the warning about the key says more
    if not any(_is_silent(reply) for reply in replies):
        return ""
    if is_link_lost:
        return (
            f"The connection to the gateway was lost while {name} was being asked, so a missing "
            "answer says nothing about the node."
        )
    if set(result.ignored) - _NO_ANSWER_OF_ITS_OWN:
        return ""
    if any(reply.is_acknowledged for reply in replies):
        return (
            f"{name} confirmed or answered another request, so it is in range. The request without "
            "an acknowledgement, or what came back for it, was probably lost."
        )
    start = f"Nothing came back from {name} for any request."
    if heard_ago is not None and -FUTURE_SLACK.total_seconds() <= heard_ago <= RECENT_SECONDS:
        return (
            f"{start} The gateway had heard it {span_text(max(0.0, heard_ago))} before, so it is "
            "probably in range; it may not answer requests (privacy settings, or a node that does "
            "not reply to strangers), or the channel was busy."
        )
    return (
        f"{start} Likely: it is out of range or too many hops away, it is asleep or off, the "
        "channel was busy, or it does not have the gateway's channel or key (or has another key "
        f"of it). The gateway's own list says when it last heard it: `{scan}` (sends nothing)."
    )


def _is_silent(reply: ProbeReply) -> bool:
    return reply.outcome is Outcome.NO_ANSWER and not reply.is_acknowledged

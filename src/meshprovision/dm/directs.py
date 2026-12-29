"""The direct neighbours a node last listed, from its stored answers to ``!directs``.

Reads the reply store and writes nothing.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

from meshprovision.dm.parse import DmCommand, parse_reply
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore, until
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import DirectsList

__all__ = ["last_directs"]

_PARSER_PREFIX: Final[str] = f"{DmCommand.DIRECTS}/"

_LISTED_AT_MOST: Final[int] = 64
"""A node lists no more neighbours than that (the fork's source, ``DIRECTS_CAP``)."""


def last_directs(cache_dir: Path, node: NodeId, *, now: float) -> DirectsList | None:
    """Return the neighbours in a node's newest list, if that is known to have them all.

    Args:
        cache_dir: The cache directory, once it passed the trust check.
        node: The node.
        now: The time, in Unix seconds. An answer dated after it does not count.

    Returns:
        ``None`` without a list, and for one with a page or a line missing, a neighbour twice
        or as many entries as a node lists at most: who is not in it may be a neighbour all the
        same. A node sorts again for each page, so one can come twice and another not at all.
    """
    replies = ReplyStore(cache_dir / REPLIES_DIRNAME).of_node(node).replies
    for reply in reversed(until(replies, now)):
        parsed = parse_reply(reply.command, reply.parts)
        if not (parsed.parser or "").startswith(_PARSER_PREFIX):
            continue
        neighbors = parsed.fields.get("neighbors")
        is_whole = parsed.fields.get("complete") is True and not parsed.unparsed
        if not is_whole or not isinstance(neighbors, list) or len(neighbors) >= _LISTED_AT_MOST:
            return None
        labels = frozenset(f"!{neighbor['node_id']}" for neighbor in neighbors)
        if len(labels) != len(neighbors):
            return None
        return DirectsList(reply.stored_at.timestamp(), labels)
    return None

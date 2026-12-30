"""The item of ``mesh next`` about nodes to ask over the radio who and where they are.

Which nodes and through which gateway is found in :mod:`meshprovision.cli.todo_probe`. Pure.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from meshprovision.hints import GATEWAY, mesh_line, named
from meshprovision.todo import Kind, Todo

__all__ = ["Needy", "nodes_to_probe"]


@dataclass(frozen=True, slots=True)
class Needy:
    """A node whose row a probe may put right.

    Attributes:
        node: Its hex digits.
        why: What is wrong with the row, in a few words.
    """

    node: str
    why: str


def nodes_to_probe(
    nodes: Sequence[Needy], more: int, *, gateways: Sequence[str], is_set: bool
) -> Todo:
    """Say which nodes' rows lack something they could tell, and how to ask them.

    Args:
        nodes: The nodes that may be asked together now, at least one.
        more: How many others there are.
        gateways: The nodes through which they may be asked, at least one.
        is_set: Whether the settings name the gateway, so that nobody has to type it.
    """
    listed = "; ".join(f"{one.node}: {one.why}" for one in nodes)
    others = f"; and {more} more" if more else ""
    them = "it" if len(nodes) == 1 else "them"
    only = len(gateways) == 1
    choice = "" if only else f" (gateway: {named(gateways)})"
    reach = () if is_set else ("--gateway", gateways[0] if only else GATEWAY)
    return Todo(
        Kind.DATABASE,
        f"Nodes you could ask over the radio who and where they are ({listed}{others}). What "
        f"asking {them} costs{choice}; this sends nothing:",
        mesh_line("probe", *(one.node for one in nodes), *reach),
        nodes[0].node if len(nodes) == 1 else "",
    )

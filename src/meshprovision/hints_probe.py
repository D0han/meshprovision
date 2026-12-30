"""What to do after ``mesh probe``: the hints of one node, and those of several. Pure."""

from __future__ import annotations

from collections.abc import Sequence

from meshprovision.hints import Hint, mesh_line
from meshprovision.hints_dm import SOON, Route

__all__ = ["after_probe", "after_probes"]


def after_probe(
    node: str,
    route: Route,
    retry: str,
    *,
    has_other_key: bool,
    has_key_doubt: bool,
    has_answer: bool,
    has_recorded: bool,
    has_version: bool,
    lora_ota: bool,
    when: str = SOON,
) -> tuple[Hint, ...]:
    """Return what follows ``mesh probe`` once its requests went out.

    Args:
        node: The node, as typed.
        route: How it was asked.
        retry: The same command line, ``""`` when it would be refused now.
        has_other_key: Whether an answer came with another key than the recorded one.
        has_key_doubt: Whether the database has no key of the node, and what its node info names
            is another node's, or another one than the gateway has.
        has_answer: Whether the node answered anything.
        has_recorded: Whether the database was changed.
        has_version: Whether its answer to ``!ver``, which is stored, still differs from the
            database.
        lora_ota: Whether the build on record has LoRaOTA.
        when: When the next command may go out.
    """
    if has_key_doubt:  # `mesh network keys` compares with recorded keys, and there is none
        return (Hint("To record its key, connect to the node itself and run:", mesh_line("adopt")),)
    if has_other_key:
        return (
            Hint("See who else was heard with a key of yours:", mesh_line("network", "keys")),
            Hint(
                "If you gave it a new key, connect to the node itself and run:", mesh_line("adopt")
            ),
        )
    if not has_answer:
        return (
            Hint("See whether anybody else hears it:", mesh_line("status")),
            *((Hint(f"{when} try once more:", retry),) if retry else ()),
        )
    hints = []
    if has_recorded:
        hints.append(Hint("See what mesh changed, and when:", mesh_line("db", "learned")))
    if has_version:
        hints.append(
            Hint(
                f"Write the firmware {node} stated to the database, without the radio:",
                mesh_line("dm", "record", node),
            )
        )
    if lora_ota:
        hints.append(
            Hint(
                f"{node} takes updates over LoRa. {when} ask what it holds:",
                route.sends("ask", node, "ota"),
            )
        )
    return tuple(hints)


def after_probes(
    route: Route, *, silent: Sequence[str], has_recorded: bool, has_conflict: bool, limit: int
) -> tuple[Hint, ...]:
    """Return what follows a probe of several nodes.

    Args:
        route: How they were asked.
        silent: The nodes that answered nothing or were not asked, without those with a key
            conflict.
        has_recorded: Whether the database was changed.
        has_conflict: Whether an answer has a key that contradicts the database.
        limit: How many nodes one probe asks without ``--max-nodes``.
    """
    hints = []
    if has_conflict:
        hints.append(
            Hint("See who else was heard with a key of yours:", mesh_line("network", "keys"))
        )
    if has_recorded:
        hints.append(Hint("See what mesh changed, and when:", mesh_line("db", "learned")))
    if silent:
        more = ("--max-nodes", str(len(silent))) if len(silent) > limit else ()
        words = ("probe", *silent, "--gateway", route.gateway, *route.reach, *more)
        text = "See whether the nodes without an answer may be asked again; this sends nothing:"
        hints.append(Hint(text, mesh_line(*words)))
    return tuple(hints)

"""What a device we are connected to has in its own node list, as facts that may be recorded.

Such a device keeps a record of every node it heard: the names, hardware model, role and public
key that node sent, and when it last heard anything of it. No record has a firmware version.
The time is that of the last packet, not of the names or the model, so nothing of another node
is dated: it fills an empty cell and is reported where it differs
(:attr:`~meshprovision.learn.decide.Trust.HEARD`). What the device says of itself is the node's
own word, from now (:attr:`~meshprovision.learn.decide.Trust.DIRECT`).

The key tells whether a record can be about our node; it is no proof, as a public key is known to
others too. With another key than the recorded one
nothing else of it counts: either another device uses the id, or the list still has the key from
before the node got a new one, which firmware keeps.

Pure: no I/O and no clock. Only the reference of a recorded key leaves this module, never a key.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Final

from meshprovision.learn.decide import (
    FUTURE_SLACK,
    KEY_COLUMN,
    Fact,
    Observation,
    Row,
    Skip,
    Trust,
)
from meshprovision.nodeid import NodeId, key_derived_id

__all__ = [
    "ANOTHER_KEY",
    "OWN_SOURCE",
    "HeardNode",
    "KeyElsewhere",
    "KeyState",
    "heard_observation",
    "key_state",
    "keys_elsewhere",
]

ANOTHER_KEY: Final[str] = "another key"
"""What is noted in place of a key that is not the recorded one."""

OWN_SOURCE: Final[str] = "device"
"""What the journal calls what the connected device says of itself."""


class KeyState(StrEnum):
    """How the key in a record compares with the one in the database, as ``--json`` names it."""

    SAME = "same"
    OTHER = "other"
    NOT_HEARD = "not_heard"
    NOT_RECORDED = "not_recorded"


@dataclass(frozen=True, slots=True)
class HeardNode:
    """One record of a device's node list, each value valid or empty.

    Attributes:
        node: The node.
        facts: What it said of itself, by column; for the device itself also what it runs.
        public_key: Its public key, ``None`` when the list has none.
        last_heard: When the device last heard it, by the device's clock; ``None`` if unknown.
        hops: Over how many relays, ``None`` if unknown.
        snr: The signal-to-noise ratio of the last packet in dB, ``None`` if unknown.
        battery: Its battery level in percent, ``None`` if unknown.
    """

    node: NodeId
    facts: Mapping[str, str] = field(default_factory=dict)
    public_key: bytes | None = field(default=None, repr=False)
    last_heard: datetime | None = None
    hops: int | None = None
    snr: float | None = None
    battery: int | None = None


@dataclass(frozen=True, slots=True)
class KeyElsewhere:
    """A key of the database that was heard under an id that is not its node's.

    Attributes:
        node: The id it was heard under.
        owner: The hex digits of the node it is recorded for.
        is_derived: Whether firmware 2.8 derives that id from the key, so that it may be the
            owner itself after an update.
    """

    node: NodeId
    owner: str
    is_derived: bool


def key_state(heard: HeardNode, recorded_key: bytes) -> KeyState:
    """Compare the key of a record with the recorded one.

    Args:
        heard: The record.
        recorded_key: The node's key in the database, ``b""`` when it has none.
    """
    if not recorded_key:
        return KeyState.NOT_RECORDED
    if heard.public_key is None:
        return KeyState.NOT_HEARD
    return KeyState.SAME if heard.public_key == recorded_key else KeyState.OTHER


def heard_observation(
    heard: HeardNode, row: Row, recorded_key: bytes, *, gateway: NodeId, now: datetime
) -> Observation | None:
    """Return what a record states of a node, ``None`` without a time or with a future one.

    Args:
        heard: The record.
        row: The node's row.
        recorded_key: The node's key in the database, ``b""`` when it has none.
        gateway: The device whose list it is from.
        now: The time, in UTC.
    """
    is_own = heard.node == gateway
    at = now if is_own else heard.last_heard
    if at is None or at > now + FUTURE_SLACK:
        return None  # what is noted with a future time would outlast every later news
    if at > now:
        at = now  # a clock a little ahead must not make a value newer than what comes next
    source = OWN_SOURCE if is_own else f"gateway {gateway.hex}"
    state = key_state(heard, recorded_key)
    values = dict(heard.facts) if state is not KeyState.OTHER else {}
    if state is KeyState.OTHER:
        values[KEY_COLUMN] = ANOTHER_KEY
    elif state is KeyState.SAME:
        values[KEY_COLUMN] = row.to_row()["public_key_ref"]
    doubts = {KeyState.OTHER: Skip.WRONG_KEY}
    if not is_own:  # the connection itself shows whose word it is
        doubts[KeyState.NOT_HEARD] = Skip.NO_KEY
    return Observation(
        Trust.DIRECT if is_own else Trust.HEARD,
        {name: Fact(value, source, at, is_dated=is_own) for name, value in values.items()},
        doubts.get(state),
    )


def keys_elsewhere(
    heard: Iterable[HeardNode], recorded: Mapping[str, bytes]
) -> tuple[KeyElsewhere, ...]:
    """Find the keys of our nodes under other ids.

    Args:
        heard: The records.
        recorded: The key of each active node of the database that has one, by hex digits.

    Returns:
        One entry per id and owner. An id for which the same key is recorded too is left out:
        that is a finding about the database, which ``mesh db verify`` reports.
    """
    owners: dict[bytes, list[str]] = {}
    for node, key in recorded.items():
        owners.setdefault(key, []).append(node)
    return tuple(
        KeyElsewhere(found.node, owner, key_derived_id(found.public_key) == found.node)
        for found in heard
        if found.public_key is not None and recorded.get(found.node.hex) != found.public_key
        for owner in owners.get(found.public_key, ())
    )

"""Reads the node list of a connected device, and what the device says of itself.

Everything here came with the configuration the library asks for when it connects; nothing is
requested and nothing is sent (``tests/unit/test_receive_only_db_scan.py``). The values came over
the air, from anybody: each is checked, cut to a sane length, or left out.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Final

from meshprovision.crypto.weakkeys import is_all_zero
from meshprovision.errors import DetectionError, NodeIdError
from meshprovision.learn.heard import HeardNode
from meshprovision.learn.sources import firmware_text, model_name, role_name
from meshprovision.nodeid import NodeId, is_always_reserved_id
from meshprovision.provisioning.detect import read_bootloader_version, read_build_env
from meshprovision.provisioning.peers import decode_public_key

if TYPE_CHECKING:
    from meshtastic.mesh_interface import MeshInterface

__all__ = ["MAX_NAME", "read_heard_nodes", "read_own_id"]

MAX_NAME: Final[int] = 64
"""The most characters of a name that are kept; firmware allows fewer."""

_MAX_HOPS: Final[int] = 7
_POWERED: Final[int] = 101
"""The battery level by which firmware says that a node has external power."""
_DEFAULT_ROLE: Final[str] = "CLIENT"


def read_own_id(iface: MeshInterface) -> NodeId:
    """Return the id of the connected device.

    Args:
        iface: The connected interface.

    Raises:
        DetectionError: If it does not say which node it is.
    """
    own = None if iface.myInfo is None else _node_id(iface.myInfo.my_node_num)
    if own is None:
        raise DetectionError(
            "The connected device does not say which node it is.",
            hint="Connect again; it may not have sent its whole configuration.",
        )
    return own


def read_heard_nodes(iface: MeshInterface, own: NodeId) -> tuple[HeardNode, ...]:
    """Read every usable record of the device's node list, its own first if it has one.

    Args:
        iface: The connected interface.
        own: The device's own id.
    """
    nodes: Any = iface.nodesByNum
    if not isinstance(nodes, Mapping):
        nodes = {}
    found: dict[NodeId, HeardNode] = {}
    for number, entry in list(nodes.items()):  # the library goes on adding to it
        node = _node_id(number)
        if node is not None and isinstance(entry, Mapping):
            found[node] = _heard(node, entry)
    mine = found.pop(own, HeardNode(own))
    # Its own entry in the list can be changed by a received packet, the metadata cannot.
    said = {column: value for column, value in mine.facts.items() if column != "hw_model"}
    facts = {**_own_facts(iface), **said}
    itself = HeardNode(own, facts, mine.public_key, battery=mine.battery)
    return (itself, *found.values())


def _node_id(number: object) -> NodeId | None:
    if not isinstance(number, int):
        return None
    try:
        node = NodeId.from_int(number)
    except NodeIdError:
        return None
    return None if is_always_reserved_id(node) else node


def _own_facts(iface: MeshInterface) -> dict[str, str]:
    """Return what the device runs, as it said in the handshake."""
    said = iface.metadata
    values = {
        "firmware_version": "" if said is None else firmware_text(said.firmware_version),
        "hw_model": "" if said is None else model_name(str(said.hw_model)),
        "build_env": read_build_env(iface),
        "bootloader_version": read_bootloader_version(iface),
    }
    return {column: value for column, value in values.items() if value}


def _heard(node: NodeId, entry: Mapping[str, Any]) -> HeardNode:
    metrics = entry.get("deviceMetrics")
    level = _whole(metrics.get("batteryLevel") if isinstance(metrics, Mapping) else None, _POWERED)
    user = entry.get("user")
    known = user if isinstance(user, Mapping) and not _is_made_up(node, user) else {}
    key = decode_public_key(known.get("publicKey"))
    return HeardNode(
        node,
        _user_facts(known) if known else {},
        None if key is None or is_all_zero(key) else key,
        last_heard=_time(entry.get("lastHeard")),
        hops=_whole(entry.get("hopsAway"), _MAX_HOPS),
        snr=_decibels(entry.get("snr")),
        battery=None if level == _POWERED else level,
    )


def _is_made_up(node: NodeId, user: Mapping[str, Any]) -> bool:
    """Whether the node sent none of this: it is empty, or what the library or firmware fills in."""
    if not any(user.get(field) for field in ("longName", "shortName", "hwModel")):
        return True
    is_named_after_id = user.get("longName") == f"Meshtastic {node.hex[-4:]}"
    has_model = user.get("hwModel") not in (None, "UNSET")
    return is_named_after_id and not has_model and not user.get("publicKey")


def _user_facts(user: Mapping[str, Any]) -> dict[str, str]:
    values = {
        "short_name": _name(user.get("shortName")),
        "long_name": _name(user.get("longName")),
        "hw_model": model_name(_text(user.get("hwModel"))),
        # The library leaves out what has its default value.
        "role": role_name(_text(user.get("role", _DEFAULT_ROLE))),
    }
    return {column: value for column, value in values.items() if value}


def _text(raw: object) -> str:
    return raw if isinstance(raw, str) else ""


def _name(raw: object) -> str:
    return _text(raw).strip()[:MAX_NAME].strip()


def _whole(raw: object, most: int) -> int | None:
    is_number = isinstance(raw, int) and not isinstance(raw, bool)
    return raw if is_number and isinstance(raw, int) and 0 <= raw <= most else None


def _decibels(raw: object) -> float | None:
    is_number = isinstance(raw, int | float) and not isinstance(raw, bool)
    return float(raw) if is_number and isinstance(raw, int | float) and math.isfinite(raw) else None


def _time(raw: object) -> datetime | None:
    """Return a time in Unix seconds as a date; the device sends 0 for none."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
        return None
    try:
        return datetime.fromtimestamp(raw, tz=UTC)
    except (OverflowError, ValueError, OSError):
        return None

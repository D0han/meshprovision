"""Reading the node list of a device: anything may be in it."""

from __future__ import annotations

import base64
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, Final

import pytest

from meshprovision.errors import DetectionError
from meshprovision.learn.heard import HeardNode
from meshprovision.nodeid import NodeId
from meshprovision.provisioning.heard_nodes import MAX_NAME, read_heard_nodes, read_own_id

pytestmark = pytest.mark.unit

_OWN: Final = NodeId.from_hex("deadbe0a")
_HILL: Final = 0xDEADBE01
_KEY: Final = bytes(range(1, 33))
_USER: Final = {
    "id": "!deadbe01",
    "longName": "Hilltop",
    "shortName": "Hill",
    "hwModel": "RAK4631",
    "role": "ROUTER",
    "publicKey": base64.b64encode(_KEY).decode(),
}


def _iface(nodes: object = None, *, number: int | None = int(_OWN), metadata: Any = None) -> Any:
    info = None if number is None else SimpleNamespace(my_node_num=number)
    return SimpleNamespace(nodesByNum=nodes, myInfo=info, metadata=metadata)


def _read(entry: object, number: object = _HILL) -> list[HeardNode]:
    return list(read_heard_nodes(_iface({number: entry}), _OWN)[1:])


def test_a_whole_record_is_read() -> None:
    entry = {
        "user": _USER,
        "lastHeard": 1000,
        "hopsAway": 0,
        "snr": -7.25,
        "deviceMetrics": {"batteryLevel": 80},
        "position": {"latitude": 1.0},
    }

    assert _read(entry) == [
        HeardNode(
            NodeId(_HILL),
            {"short_name": "Hill", "long_name": "Hilltop", "hw_model": "RAK4631", "role": "ROUTER"},
            _KEY,
            datetime.fromtimestamp(1000, tz=UTC),
            0,
            -7.25,
            80,
        )
    ]


def test_a_role_the_library_leaves_out_is_the_default_one() -> None:
    [heard] = _read({"user": {"longName": "Hilltop"}})

    assert heard.facts == {"long_name": "Hilltop", "role": "CLIENT"}


@pytest.mark.parametrize(
    "user",
    [
        None,
        "text",
        {},
        {"id": "!deadbe01"},
        {"longName": "Meshtastic be01", "shortName": "be01", "hwModel": "UNSET"},
        {"longName": "Meshtastic be01", "shortName": "be01"},
    ],
)
def test_a_node_that_told_nothing_of_itself_has_no_facts(user: object) -> None:
    [heard] = _read({"user": user})

    assert (heard.facts, heard.public_key) == ({}, None)


@pytest.mark.parametrize("more", [{"hwModel": "RAK4631"}, {"publicKey": _USER["publicKey"]}])
def test_the_factory_name_of_a_real_node_counts(more: dict[str, str]) -> None:
    [heard] = _read({"user": {"longName": "Meshtastic be01", **more}})

    assert heard.facts["long_name"] == "Meshtastic be01"


@pytest.mark.parametrize(
    "entry",
    [
        {"lastHeard": 0, "snr": float("nan"), "hopsAway": -1},
        {"lastHeard": -5, "snr": float("inf"), "hopsAway": 8},
        {"lastHeard": True, "snr": True, "hopsAway": True},
        {"lastHeard": 10**30, "snr": "5", "hopsAway": "1"},
        {"lastHeard": None, "snr": None, "deviceMetrics": {"batteryLevel": 101}},
        {"lastHeard": "x", "deviceMetrics": {"batteryLevel": 102}},
        {"deviceMetrics": 5, "user": {"publicKey": "!", "longName": "", "hwModel": 7}},
        {"user": {"publicKey": base64.b64encode(bytes(32)).decode(), "hwModel": "NEW_BOARD"}},
    ],
)
def test_what_is_out_of_range_is_unknown(entry: dict[str, Any]) -> None:
    [heard] = _read(entry)

    assert (heard.last_heard, heard.snr, heard.hops, heard.battery) == (None,) * 4
    assert heard.public_key is None
    assert set(heard.facts) <= {"role"}


@pytest.mark.parametrize(
    ("number", "entry"),
    [(0, {}), (0xFFFFFFFF, {}), (2**40, {}), (True, {}), ("deadbe01", {}), (_HILL, None)],
)
def test_what_is_no_record_of_a_node_is_skipped(number: object, entry: object) -> None:
    assert _read(entry, number) == []


def test_a_long_name_is_cut() -> None:
    [heard] = _read({"user": {"longName": "  =A1+" + "x" * 500, "hwModel": "RAK4631"}})

    assert len(heard.facts["long_name"]) == MAX_NAME
    assert heard.facts["long_name"].startswith("=A1+x")


def test_the_device_comes_first_with_what_it_runs() -> None:
    metadata = SimpleNamespace(firmware_version="2.8.4.abc1234", bootloader_version=0, hw_model=9)
    own = {"user": _USER, "lastHeard": 5, "deviceMetrics": {"batteryLevel": 55}}
    iface = _iface({_HILL: {}, int(_OWN): own}, metadata=metadata)

    itself, other = read_heard_nodes(iface, _OWN)

    assert (itself.node, itself.last_heard, itself.battery) == (_OWN, None, 55)
    assert itself.public_key == _KEY
    assert itself.facts["firmware_version"] == "2.8.4.abc1234"
    assert itself.facts["long_name"] == "Hilltop"
    assert itself.facts["hw_model"] == "RAK4631"
    assert other.node == NodeId(_HILL)
    assert "firmware_version" not in other.facts


@pytest.mark.parametrize(
    "metadata", [None, SimpleNamespace(firmware_version="", bootloader_version=0, hw_model=0)]
)
def test_the_model_of_the_device_itself_is_not_taken_from_the_list(metadata: Any) -> None:
    """A received packet can change that entry."""
    [itself] = read_heard_nodes(_iface({int(_OWN): {"user": _USER}}, metadata=metadata), _OWN)

    assert "hw_model" not in itself.facts


@pytest.mark.parametrize("nodes", [None, [], "x"])
def test_without_a_list_there_is_the_device_alone(nodes: object) -> None:
    assert read_heard_nodes(_iface(nodes), _OWN) == (HeardNode(_OWN),)


@pytest.mark.parametrize("number", [None, 0, 0xFFFFFFFF])
def test_a_device_that_does_not_say_which_node_it_is_is_refused(number: int | None) -> None:
    with pytest.raises(DetectionError, match="does not say which node"):
        read_own_id(_iface(number=number))


def test_the_own_id_is_read() -> None:
    assert read_own_id(_iface()) == _OWN

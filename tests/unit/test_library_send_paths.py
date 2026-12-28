"""What in the pinned meshtastic library can put a packet on the mesh, and what connecting runs.

``mesh dm listen`` promises to send no mesh packet. Every such packet goes through
``MeshInterface._sendPacket``, the only code that fills ``ToRadio.packet``. Here the
library's own source is searched for whatever leads there, by method name (so rather too
much than too little), and the methods that connecting, receiving and closing run are
checked not to. A library update that changes this fails here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import meshtastic
import pytest

from tests.library_sends import called_names, library_functions, mesh_senders

pytestmark = pytest.mark.unit

_LIBRARY = Path(meshtastic.__file__).parent

CONNECT_PATH = (
    "__init__",
    "connect",
    "myConnect",
    "_reconnect",
    "_startConfig",
    "_waitConnected",
    "waitForConfig",
    "_connected",
    "_startHeartbeat",
    "sendHeartbeat",
    "_handleConfigComplete",
    "setChannels",
    "_handleFromRadio",
    "_handlePacketFromRadio",
    "_handleQueueStatusFromRadio",
    "_disconnected",
    "_sendDisconnect",
    "close",
)


def test_the_known_senders_are_found() -> None:
    assert {
        "_sendPacket",
        "sendData",
        "sendText",
        "sendAlert",
        "sendPosition",
        "sendTraceRoute",
        "sendTelemetry",
        "sendWaypoint",
        "deleteWaypoint",
        "getNode",
        "_sendAdmin",
        "requestConfig",
        "requestChannels",
        "ensureSessionKey",
        "getMetadata",
        "writeConfig",
        "writeChannel",
        "setOwner",
        "setTime",
        "reboot",
    } <= mesh_senders()


def test_connecting_receiving_and_closing_lead_to_none_of_them() -> None:
    functions = library_functions()

    assert [name for name in CONNECT_PATH if name not in functions] == []
    assert mesh_senders() & set(CONNECT_PATH) == set()


def test_the_receive_handlers_call_none_of_them() -> None:
    tree = ast.parse((_LIBRARY / "__init__.py").read_text(encoding="utf-8"))

    assert called_names(tree) & mesh_senders() == set()


def test_only_send_packet_fills_the_packet_of_a_message_to_the_radio() -> None:
    filling = [
        name
        for name, nodes in library_functions().items()
        for node in nodes
        if "toRadio.packet.CopyFrom" in ast.unparse(node)
    ]
    assert filling == ["_sendPacket"]

"""The installed meshtastic library is the commit pyproject.toml pins."""

from __future__ import annotations

import importlib

import pytest

pytestmark = pytest.mark.unit


def test_installed_meshtastic_carries_protobufs_v2_8_3() -> None:
    # The pinned commit keeps upstream's version string (2.7.11), so pip may
    # leave an older commit in an existing venv; this fails such a venv loudly.
    mesh_pb2 = importlib.import_module("meshtastic.protobuf.mesh_pb2")
    numbers = {value.name: value.number for value in mesh_pb2.HardwareModel.DESCRIPTOR.values}
    # NODARA (151) is the first model past the previous pin (protobufs v2.8.1).
    assert numbers.get("NODARA") == 151, (
        "meshtastic is older than the commit pyproject.toml pins; reinstall it: "
        'pip install --force-reinstall --no-deps "meshtastic @ '
        'git+https://github.com/meshtastic/python.git@c02cc5523925a348e50e46151fb67511bd9be2a4"'
    )
    importlib.import_module("meshtastic.protobuf.field_metadata_pb2")

"""The written admin-key-loss procedures, followed literally, leave the lost key nowhere.

Round 76 F1/F2: the refusal's hint and docs/security.md's "Rotating an admin
node's key" are executed here step by step on fake devices, and the end
state is checked on every device and in the ``Keys`` sheet.
"""

from __future__ import annotations

import base64
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.crypto.keys import generate_keypair
from meshprovision.db import ods
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.errors import ExitCode
from tests.e2e.conftest import FakeMeshInterface, invoke
from tests.unit.conftest import edit_ods_cell

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_PORT = ("--port", "/dev/ttyFAKE0", "--yes")


def _provision(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, iface: FakeMeshInterface
) -> str:
    bus.use(iface)
    result = invoke(runner, ["provision", *_PORT], env)
    assert result.exit_code == 0, result.output
    return result.stderr


def _key_materials(env: dict[str, str]) -> list[bytes]:
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    return [KeyRecord.from_row(row).material() for row in loaded.keys]


def _lose_key(iface: FakeMeshInterface) -> bytes:
    """Give the same physical device a new keypair (firmware #7449); return the old public key."""
    old = bytes(iface.localNode.localConfig.security.public_key)
    fresh = generate_keypair()
    iface.localNode.localConfig.security.public_key = fresh.public
    iface.localNode.localConfig.security.private_key = fresh.private.reveal()
    return old


def test_the_refusal_hint_followed_literally_leaves_the_lost_key_authorized_nowhere(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, write_template: Callable[..., Path]
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[]))
    admin = bus.use(FakeMeshInterface("aaaa0001"))
    bootstrap = invoke(runner, ["admin", "bootstrap", *_PORT, "--ref", "ADMIN1"], env)
    assert bootstrap.exit_code == 0, bootstrap.output
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1"]))
    fleet = FakeMeshInterface("bbbb0001")
    _provision(runner, env, bus, fleet)
    _provision(runner, env, bus, admin)
    old_key = _lose_key(admin)
    assert old_key in fleet.admin_keys

    bus.use(admin)
    refused = invoke(runner, ["provision", *_PORT], env)
    assert refused.exit_code == ExitCode.PROVISIONING
    command = re.search(r"`(mesh admin import [^`]*)`", refused.stderr)
    assert command is not None
    assert "ADMIN1_pub" in refused.stderr
    # The base64 public key the device itself shows.
    new_b64 = base64.b64encode(bytes(admin.localNode.localConfig.security.public_key)).decode()
    argv = shlex.split(command.group(1).replace("<public key>", new_b64))[1:]
    assert argv[:2] == ["admin", "import"]
    imported = invoke(runner, argv, env)
    assert imported.exit_code == 0, imported.output
    assert "!bbbb0001" in imported.stderr

    _provision(runner, env, bus, admin)
    _provision(runner, env, bus, fleet)

    assert old_key not in fleet.admin_keys
    assert old_key not in admin.admin_keys
    assert old_key not in _key_materials(env)
    assert fleet.admin_keys == (bytes(admin.localNode.localConfig.security.public_key),)


def test_rotating_an_admin_named_by_hex_follows_the_documented_cell_edit(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, write_template: Callable[..., Path]
) -> None:
    """F2: once out of admin_nodes, only the node's own cell keeps it admin-bearing."""
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[]))
    admin = bus.use(FakeMeshInterface("aaaa0001"))
    assert invoke(runner, ["admin", "bootstrap", *_PORT], env).exit_code == 0
    replacement = bus.use(FakeMeshInterface("cccc0001"))
    assert invoke(runner, ["admin", "bootstrap", *_PORT, "--ref", "ADMIN2"], env).exit_code == 0
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["aaaa0001"]))
    fleet = FakeMeshInterface("bbbb0001")
    for iface in (fleet, admin, replacement):
        _provision(runner, env, bus, iface)
    old_key = _lose_key(admin)

    # Step 1 (replacement under a new ref) and step 2 (out of admin_nodes).
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN2"]))
    # Step 3: re-provision the fleet.
    for iface in (fleet, replacement):
        _provision(runner, env, bus, iface)
    # Step 4 still refuses: the node's own row lists aaaa0001_pub.
    admin.localNode.written_sections.clear()
    bus.use(admin)
    refused = invoke(runner, ["provision", *_PORT], env)
    assert refused.exit_code == ExitCode.PROVISIONING
    assert admin.localNode.written_sections == []

    # The documented hand-edit: drop <hex>_pub from that node's own cell.
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    rows = [NodeRecord.from_row(row) for row in ods.load_database(db_path).nodes]
    index = next(i for i, row in enumerate(rows) if row.node_id == "aaaa0001")
    assert "aaaa0001_pub" in rows[index].authorized_admin_keys
    kept = ";".join(ref for ref in rows[index].authorized_admin_keys if ref != "aaaa0001_pub")
    edit_ods_cell(db_path, "Nodes", "authorized_admin_keys", index + 2, kept)
    assert invoke(runner, ["db", "verify"], env).exit_code == 0

    _provision(runner, env, bus, admin)

    for iface in (fleet, replacement, admin):
        assert old_key not in iface.admin_keys
    assert old_key not in _key_materials(env)

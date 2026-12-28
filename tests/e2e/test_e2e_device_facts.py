"""End to end: the device facts provision and adopt read (hardware id, notifications)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from meshtastic.protobuf import mesh_pb2

from meshprovision.crypto.keys import generate_keypair
from meshprovision.db import ods, pending_keys
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, ManagementMode
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.provisioning import detect, fromradio_capture
from meshprovision.provisioning.renumbered import PENDING_KEY_EVIDENCE
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair
    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_HW = b"\x5a" * 16
_MORE = "... and 5 more device notification(s), not kept"


def _emit(message: str, kind: int) -> None:
    """Deliver one client notification as the reader thread would."""
    frame = mesh_pb2.FromRadio(
        clientNotification=mesh_pb2.ClientNotification(
            level=mesh_pb2.LogRecord.Level.ERROR, message=message, type=kind
        )
    ).SerializeToString()
    fromradio_capture._capture(object(), frame)


@pytest.fixture
def notifying_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """The device sends one notification before the plan, and one at each later read."""
    original = detect.read_live_config
    calls = {"n": 0}

    def _read(iface: object) -> detect.LiveConfig:
        calls["n"] += 1
        kind = mesh_pb2.ClientNotification.LORA_REGION_REQUIRES_LICENSE
        _emit("before the plan" if calls["n"] == 1 else "after the writes", kind)
        return original(iface)  # type: ignore[arg-type]

    monkeypatch.setattr(detect, "read_live_config", _read)


@pytest.mark.usefixtures("notifying_reads")
def test_provision_records_the_hardware_id_and_reports_notifications(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = bus.use(FakeMeshInterface("deadbe01"))
    iface.myInfo.device_id = _HW

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["plan"]["device_id"] == _HW.hex()
    assert [n["message"] for n in document["device_notifications"]] == ["before the plan"]
    assert document["device_notifications"][0]["type"] == "LORA_REGION_REQUIRES_LICENSE"
    assert "device notification: LORA_REGION_REQUIRES_LICENSE (ERROR): after the writes" in (
        result.stderr
    )
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    assert NodeRecord.from_row(loaded.nodes[0]).device_id == _HW.hex()


@pytest.mark.usefixtures("notifying_reads")
def test_provision_without_json_ends_with_every_notification_of_the_run(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    """check2 #2: the later ones are not in --json, so the human output lists them all."""
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    flat = " ".join(result.stderr.split())
    summary = flat[flat.index("Device notifications this run") :]
    assert "before the plan" in summary
    assert "after the writes" in summary


@pytest.mark.usefixtures("notifying_reads")
def test_provision_json_keeps_one_document_without_the_final_list(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    json.loads(result.stdout)
    assert "Device notifications this run" not in result.stderr


@pytest.mark.usefixtures("notifying_reads")
def test_adopt_json_carries_the_hardware_id_and_notifications(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    iface = bus.use(FakeMeshInterface("deadbe01", short_name="AB01", long_name="Adopted 01"))
    iface.myInfo.device_id = _HW

    result = invoke(runner, ["adopt", "--port", "/dev/ttyFAKE0", "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["device_id"] == _HW.hex()
    assert [n["message"] for n in document["device_notifications"]] == ["before the plan"]
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    assert NodeRecord.from_row(loaded.nodes[0]).device_id == _HW.hex()


def test_a_new_id_on_a_recorded_board_is_refused_as_renumbered(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, seed_db
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", device_id=_HW.hex())])
    iface = bus.use(FakeMeshInterface("cafe0002"))
    iface.myInfo.device_id = _HW

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--dry-run"], env)

    assert result.exit_code == 5, result.stderr
    assert "mesh db renumber deadbe01 cafe0002 --force" in result.stderr


@pytest.mark.parametrize("command", ["provision", "adopt"])
def test_an_interrupted_2_8_key_write_on_a_recorded_board_tells_the_pending_key_story(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    command: str,
) -> None:
    """R81 L1: the matching device_id hid the pending keypair and steered to --force."""
    old = NodeId.from_hex("deadbe01")
    pub, priv = KeyRecord.for_keypair(old.hex, keypair, origin=KeyOrigin.GENERATED)
    db_path = seed_db(
        nodes=[
            NodeRecord(
                node_id=old.hex,
                management=ManagementMode.TEMPLATE,
                short_name="MT01",
                long_name="Roof MT01",
                device_id=_HW.hex(),
            )
        ],
        keys=[pub, priv],
    )
    pending = generate_keypair()
    pending_keys.write_pending(db_path, old, pending, now=datetime.now(UTC))
    new = key_derived_id(pending.public)
    iface = bus.use(
        FakeMeshInterface(
            new.hex,
            short_name="MT01",
            long_name="Roof MT01",
            firmware_version="2.8.0.47db0e3",
            derive_id_from_key=True,
        )
    )
    iface.localNode.localConfig.security.public_key = pending.public
    iface.localNode.localConfig.security.private_key = pending.private.reveal()
    iface.localNode.localConfig.lora.region = 3
    iface.myInfo.device_id = _HW

    result = invoke(runner, [command, "--port", "/dev/ttyFAKE0", "--dry-run"], env)

    assert result.exit_code == 5, result.stderr
    assert PENDING_KEY_EVIDENCE in result.stderr
    assert f"`mesh db renumber {old.hex} {new.hex}`" in result.stderr
    assert "--force" not in result.stderr
    assert "hardware recorded for" not in result.stderr


@pytest.fixture
def flooding_reads(monkeypatch: pytest.MonkeyPatch) -> None:
    """R81 N1: the device sends 105 notifications before the plan, and 3 at each later read."""
    original = detect.read_live_config
    calls = {"n": 0}

    def _read(iface: object) -> detect.LiveConfig:
        calls["n"] += 1
        for index in range(105 if calls["n"] == 1 else 3):
            _emit(f"flood {index}", mesh_pb2.ClientNotification.LORA_REGION_REQUIRES_LICENSE)
        return original(iface)  # type: ignore[arg-type]

    monkeypatch.setattr(detect, "read_live_config", _read, raising=True)


@pytest.mark.usefixtures("flooding_reads")
def test_provision_json_keeps_a_hundred_notifications_and_says_how_many_more(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(
        runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--dry-run", "--json"], env
    )

    assert result.exit_code == 0, result.stderr
    assert len(json.loads(result.stdout)["device_notifications"]) == 100
    assert result.stderr.count(_MORE) == 1


@pytest.mark.usefixtures("flooding_reads")
def test_provision_keeps_a_hundred_notifications_and_says_how_many_more(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert "flood 99" in result.stderr
    assert "flood 100" not in result.stderr
    assert f"warning: {_MORE}\n" in result.stderr  # before the plan
    assert "warning: ... and 3 more device notification(s), not kept\n" in result.stderr
    assert "Device notifications this run (108):" in result.stderr
    assert "  ... and 8 more device notification(s), not kept\n" in result.stderr


@pytest.mark.usefixtures("flooding_reads")
def test_adopt_keeps_a_hundred_notifications_and_warns_how_many_more(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    bus.use(FakeMeshInterface("deadbe01", short_name="AB01", long_name="Adopted 01"))

    result = invoke(runner, ["adopt", "--port", "/dev/ttyFAKE0", "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    document = json.loads(result.stdout)
    assert len(document["device_notifications"]) == 100
    assert _MORE in document["warnings"]


@pytest.mark.parametrize("command", ["provision", "adopt"])
def test_the_firmware_build_is_read_recorded_and_listed(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, command: str
) -> None:
    iface = bus.use(FakeMeshInterface("deadbe01", short_name="AB01", long_name="Adopted 01"))
    if command == "provision":
        iface = bus.use(FakeMeshInterface("deadbe01"))
    iface.myInfo.pio_env = "seeed_solar-tiny-router"
    iface.metadata.bootloader_version = 0x020603

    dry = invoke(runner, [command, "--port", "/dev/ttyFAKE0", "--dry-run", "--json"], env)
    result = invoke(runner, [command, "--port", "/dev/ttyFAKE0", "--yes", "--json"], env)

    facts = {
        "build_env": "seeed_solar-tiny-router",
        "bootloader_version": "2.6.3",
        "lora_ota": "node",
    }
    for run in (dry, result):
        assert run.exit_code == 0, run.stderr
        document = json.loads(run.stdout)
        shown = document["plan"] if command == "provision" else document
        assert facts.items() <= shown.items()
    listed = invoke(runner, ["db", "list", "--json"], env)
    [node] = json.loads(listed.stdout)["nodes"]
    assert facts.items() <= node.items()

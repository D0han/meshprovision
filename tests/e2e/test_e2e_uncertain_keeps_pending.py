"""An UNCERTAIN run never deletes a pending keypair the device may hold.

Round 76 T1, T2, T5: each test here kills one surviving mutant that would
delete the write-ahead file (``mesh provision``'s only record of a key it
sent, or is recovering) after a run that did not persist.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.crypto.keys import generate_keypair
from meshprovision.db import ods, pending_keys
from meshprovision.errors import ExitCode
from meshprovision.nodeid import NodeId, key_derived_id
from meshprovision.provisioning import apply as apply_mod
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair
    from meshprovision.provisioning.detect import LiveConfig
    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_ARGS = ("provision", "--port", "/dev/ttyFAKE0", "--yes")
_NODE = NodeId.from_hex("deadbe01")


def test_a_failed_final_read_back_after_the_key_was_sent_keeps_the_pending_keypair(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, monkeypatch: pytest.MonkeyPatch
) -> None:
    """T1: the verify read-back fails after ``security`` went out."""
    iface = bus.use(FakeMeshInterface(_NODE.hex))
    real_read = apply_mod.detect.read_live_config

    def read_unless_keyed(device: Any) -> LiveConfig:
        if "security" in iface.localNode.written_sections:
            raise RuntimeError("simulated flaky read after the key write")
        return real_read(device)

    monkeypatch.setattr(apply_mod.detect, "read_live_config", read_unless_keyed)
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"
    db_path = Path(env["MESHPROVISION_DB_PATH"])

    result = invoke(runner, list(_ARGS), env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "could not read back the device state" in result.stderr
    assert "security" in iface.localNode.written_sections
    held = pending_keys.load_pending(db_path, _NODE)
    assert held is not None
    assert bytes(iface.localNode.localConfig.security.public_key) == held.public
    assert not ods.load_database(db_path).nodes


def test_a_different_node_at_the_final_verify_keeps_the_pending_keypair(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    """T1: the identity check at the final verify fails after ``security`` went out."""
    iface = bus.use(FakeMeshInterface(_NODE.hex))
    # A factory run connects three times: open, after the lora reboot, final verify.
    bus.then(iface, FakeMeshInterface("cafe0002"))
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"
    db_path = Path(env["MESHPROVISION_DB_PATH"])

    result = invoke(runner, list(_ARGS), env)

    assert bus.served == [_NODE.hex, _NODE.hex, "cafe0002"]
    assert result.exit_code == ExitCode.PROVISIONING
    assert "security" in iface.localNode.written_sections
    held = pending_keys.load_pending(db_path, _NODE)
    assert held is not None
    assert bytes(iface.localNode.localConfig.security.public_key) == held.public


def test_a_recovery_run_that_fails_before_security_keeps_the_recovered_keypair(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus, keypair_factory: Callable[[], KeyPair]
) -> None:
    """T2: the recovered file is the only record of the key the device holds."""
    held = keypair_factory()
    dev = bus.use(
        FakeMeshInterface(
            _NODE.hex,
            short_name="MT00",
            long_name="Meshtastic MT00",
            firmware_version="2.6.0",
            fail_sections=frozenset({"lora"}),
        )
    )
    dev.localNode.localConfig.security.public_key = held.public
    dev.localNode.localConfig.security.private_key = held.private.reveal()
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    pending_keys.write_pending(db_path, _NODE, held, now=datetime(2026, 12, 1, tzinfo=UTC))
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"

    result = invoke(runner, list(_ARGS), env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "security" not in dev.localNode.written_sections
    recovered = pending_keys.load_pending(db_path, _NODE)
    assert recovered is not None
    assert recovered.matches(public=held.public, private=held.private)


def test_an_uncertain_renumber_recovery_keeps_the_old_ids_pending_keypair(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> None:
    """T5: the old-id file is cleared only once the row is saved under the new id."""
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    pending = generate_keypair()
    pending_keys.write_pending(db_path, _NODE, pending, now=datetime.now(tz=UTC))
    new = key_derived_id(pending.public)
    dev = FakeMeshInterface(
        new.hex,
        short_name="MT00",
        long_name="Meshtastic MT00",
        fail_sections=frozenset({"lora"}),
    )
    dev.localNode.localConfig.security.public_key = pending.public
    dev.localNode.localConfig.security.private_key = pending.private.reveal()
    bus.use(dev)
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"

    result = invoke(runner, list(_ARGS), env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert f"holds the pending keypair of {_NODE.display}" in result.stderr
    assert not ods.load_database(db_path).nodes
    kept = pending_keys.load_pending(db_path, _NODE)
    assert kept is not None
    assert kept.matches(public=pending.public, private=pending.private)

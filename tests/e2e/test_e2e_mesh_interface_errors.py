"""A ``MeshInterfaceError`` at any apply step stops the run cleanly, never a traceback.

Round 76 T6: each of :func:`~meshprovision.provisioning.apply.apply_plan`'s
settings commit, mid-plan identity read and final read-back catches the
library's own error types (``connection.device_io_errors()``) beside
``DEVICE_EXCEPTIONS``; without them a ``MeshInterfaceError`` there escapes
as an unexpected error, leaving no UNCERTAIN report and no pending-key note.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from meshtastic.mesh_interface import MeshInterface

from meshprovision.db import ods
from meshprovision.errors import ExitCode
from meshprovision.provisioning import apply as apply_mod
from tests.e2e import conftest as e2e_conftest
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e


def _raise(*_args: Any, **_kwargs: Any) -> Any:
    raise MeshInterface.MeshInterfaceError("simulated mesh interface failure")


def _patch_commit(monkeypatch: pytest.MonkeyPatch, iface: FakeMeshInterface) -> None:
    monkeypatch.setattr(e2e_conftest._FakeConnectionNode, "commitSettingsTransaction", _raise)


def _patch_identity_read(monkeypatch: pytest.MonkeyPatch, iface: FakeMeshInterface) -> None:
    real = apply_mod.detect.read_node_id

    def read(device: Any) -> Any:
        if iface.localNode.written_sections:
            _raise()
        return real(device)

    monkeypatch.setattr(apply_mod.detect, "read_node_id", read)


def _patch_final_read_back(monkeypatch: pytest.MonkeyPatch, iface: FakeMeshInterface) -> None:
    real = apply_mod.detect.read_live_config

    def read(device: Any) -> Any:
        if "security" in iface.localNode.written_sections:
            _raise()
        return real(device)

    monkeypatch.setattr(apply_mod.detect, "read_live_config", read)


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        (_patch_commit, "Could not commit the settings transaction"),
        (_patch_identity_read, "could not confirm the node's identity"),
        (_patch_final_read_back, "could not read back the device state"),
    ],
    ids=["commit", "mid-plan-identity", "final-read-back"],
)
def test_a_mesh_interface_error_leaves_an_uncertain_report_not_a_crash(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    monkeypatch: pytest.MonkeyPatch,
    patch: Any,
    message: str,
) -> None:
    iface = bus.use(FakeMeshInterface("deadbe01"))
    patch(monkeypatch, iface)
    env["MESHPROVISION_LOG_LEVEL"] = "ERROR"

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "UNCERTAIN" in result.stderr
    assert message in result.stderr
    assert "simulated mesh interface failure" in result.stderr
    assert not ods.load_database(Path(env["MESHPROVISION_DB_PATH"])).nodes

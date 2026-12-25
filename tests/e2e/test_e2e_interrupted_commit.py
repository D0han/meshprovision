"""``mesh provision`` interrupted before its settings transaction was committed."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.errors import ExitCode
from meshprovision.provisioning.apply import FAILED_COMMIT_HINT
from tests.e2e.conftest import FakeMeshInterface, _FakeConnectionNode, invoke

if TYPE_CHECKING:
    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

_ARGS = ["provision", "--port", "/dev/ttyFAKE0", "--yes"]


@pytest.mark.parametrize("interrupts", [1, 2])
def test_an_interrupted_commit_is_reported_and_leaves_the_database_alone(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    monkeypatch: pytest.MonkeyPatch,
    interrupts: int,
) -> None:
    dev = bus.use(FakeMeshInterface("deadbe01", firmware_version="2.7.11"))
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    assert invoke(runner, _ARGS, env).exit_code == int(ExitCode.OK)
    before = db_path.read_bytes()
    template = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    text = template.read_text(encoding="utf-8")
    assert text.count("  hop_limit: 3\n") == 1
    template.write_text(text.replace("  hop_limit: 3\n", "  hop_limit: 6\n"), encoding="utf-8")
    dev.localNode.transaction_calls.clear()

    left = interrupts
    commit = _FakeConnectionNode.commitSettingsTransaction

    def _interrupted(node: _FakeConnectionNode) -> None:
        nonlocal left
        if left:
            left -= 1
            raise KeyboardInterrupt
        commit(node)

    monkeypatch.setattr(_FakeConnectionNode, "commitSettingsTransaction", _interrupted)
    result = invoke(runner, _ARGS, env)

    assert result.exit_code == int(ExitCode.INTERRUPTED)
    stderr = " ".join(result.stderr.split())
    assert "Interrupted." in stderr
    assert "sending the commit once more" in stderr
    committed = dev.localNode.transaction_calls[-1] == "<commit>"
    assert committed is (interrupts == 1)
    assert (FAILED_COMMIT_HINT in stderr) is (interrupts == 2)
    assert db_path.read_bytes() == before

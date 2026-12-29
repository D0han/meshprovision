"""Runs the cookbook's recipes for devices and fleets in the order they are written.

Each ``bash`` block runs against a stand-in device, the ``yaml`` block becomes
``config/fleets.yaml``, and each line of a ``text`` block has to be in the output
so far of its section, fingerprints aside. A recipe that needs a later one fails here.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest
from click.testing import _NamedTextIOWrapper

from meshprovision.db.nodes import NodeRecord
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_COOKBOOK = (Path(__file__).resolve().parents[2] / "docs" / "cookbook.md").read_text("utf-8")
_FENCE = re.compile(r"^```(\w*)\n(.*?)^```", re.MULTILINE | re.DOTALL)
_SECTIONS: Final = (
    "First-time setup",
    "Register an admin node",
    "Provision a new node",
    "Adopt a deployed node",
    "Organise nodes in fleets",
)
_ANOTHER_WAY: Final = "mesh admin import ADMIN1=<BASE64>"
"""Instead of the bootstrap before it, so not run after it."""

_FAILS_FOR_A_REASON: Final = {("First-time setup", "mesh db verify"): 4}
"""The recipe shows this error and says why it is expected."""


def _blocks(section: str) -> list[tuple[str, str]]:
    _, _, rest = _COOKBOOK.partition(f"\n## {section}\n")
    assert rest, section
    return _FENCE.findall(rest.partition("\n## ")[0])


def _plain(text: str) -> str:
    return re.sub(r"sha256:[0-9a-f]+", "sha256:*", text)


def _devices() -> dict[str, FakeMeshInterface]:
    mill = FakeMeshInterface("deadbe02", short_name="MILL", long_name="Old mill")
    return {
        "admin": FakeMeshInterface("deadbe0a"),
        "new": FakeMeshInterface("deadbe01"),
        "deployed": mill,
        "alice": FakeMeshInterface("deadbe03"),
        "sensor": FakeMeshInterface("deadbe05"),
    }


def _device_for(section: str, line: str) -> str:
    """Return which device the reader has connected for this line."""
    if section == "Adopt a deployed node":
        return "deployed"
    if section == "Organise nodes in fleets":
        return "sensor" if "--host" in line else "alice"
    if section == "Register an admin node" or line.startswith("mesh peers"):
        return "admin"
    return "new"


def test_the_recipes_work_in_the_order_they_are_written(
    runner: CliRunner,
    cli_env: dict[str, str],
    bus: DeviceBus,
    fake_serial_ports: Callable[..., None],
    fake_ble_devices: Callable[..., None],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_NamedTextIOWrapper, "isatty", lambda _: True, raising=False)
    fake_serial_ports("/dev/ttyACM0")
    fake_ble_devices("AA:BB:CC:DD:EE:FF")
    contact = cli_env["MESHPROVISION_CONTACT"]
    first = {key: value for key, value in cli_env.items() if key != "MESHPROVISION_CONTACT"}
    devices = _devices()

    for section in _SECTIONS:
        output = ""
        for language, block in _blocks(section):
            if language == "yaml":
                Path("config/fleets.yaml").write_text(block, encoding="utf-8")
            for line in block.splitlines() if language == "bash" else ():
                if line == _ANOTHER_WAY:
                    continue
                bus.use(devices[_device_for(section, line)])
                is_init = line == "mesh init"
                result = invoke(
                    runner,
                    shlex.split(line, comments=True)[1:],
                    {**(first if is_init else cli_env), "COLUMNS": "100"},
                    input=f"y\n{contact}\ny\ny\n" if is_init else "y\n",
                )
                output += result.stdout + result.stderr
                expected = _FAILS_FOR_A_REASON.get((section, line), 0)
                assert result.exit_code == expected, f"{line}\n{result.stderr}"
                if is_init:
                    template = Path("config/template.yaml")
                    text = template.read_text(encoding="utf-8")
                    assert "admin_nodes: []" in text
                    template.write_text(
                        text.replace("admin_nodes: []", "admin_nodes: [ADMIN1]"), encoding="utf-8"
                    )
            if language == "text":
                printed = {_plain(line).rstrip() for line in output.splitlines()}
                shown = {_plain(line).rstrip() for line in block.splitlines()} - {"..."}
                assert shown <= printed, sorted(shown - printed)


def test_a_wrong_command_is_undone_by_a_backup_and_not_by_the_known_good_copy(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe05")])

    def archived() -> bool:
        listed = json.loads(invoke(runner, ["db", "list", "--json"], env).stdout)
        return bool(listed["nodes"][0]["archived_at"])

    forgotten = invoke(runner, ["db", "forget", "deadbe05", "--yes"], env)
    listing = json.loads(invoke(runner, ["db", "backup", "--list", "--json"], env).stdout)
    assert forgotten.exit_code == 0, forgotten.stderr
    assert archived()

    invoke(runner, ["db", "restore", "--known-good", "--yes"], env)
    assert archived()

    restored = invoke(runner, ["db", "restore", listing["backups"][0]["path"], "--yes"], env)
    assert restored.exit_code == 0, restored.stderr
    assert not archived()

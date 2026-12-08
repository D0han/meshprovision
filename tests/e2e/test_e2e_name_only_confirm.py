"""A plan that only changes the node's names still asks before writing them.

Round 76 T4: the confirmation gate is ``not change_plan.is_empty``, which
counts the owner names; a gate on the config sections alone would send
``setOwner`` unprompted.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from meshprovision.errors import ExitCode
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_ARGS = ("provision", "--port", "/dev/ttyFAKE0")


def _renamed_provisioned_node(
    runner: CliRunner, env: dict[str, str], bus: DeviceBus
) -> FakeMeshInterface:
    iface = bus.use(FakeMeshInterface("deadbe01"))
    assert invoke(runner, [*_ARGS, "--yes"], env).exit_code == 0
    recorded = iface.user["shortName"]
    iface.user["shortName"] = "ZZ99"
    dry = invoke(runner, [*_ARGS, "--dry-run", "--json"], env)
    assert dry.exit_code == 0
    plan = json.loads(dry.stdout)["plan"]
    assert plan["sections"] == []
    assert plan["name_change"]["desired_short_name"] == recorded
    assert not plan["key_plan"]["regenerate"]
    assert not plan["key_plan"]["change_admin_keys"]
    return iface


@pytest.mark.parametrize(
    ("args", "answer", "exit_code"),
    [
        (("--interactive",), "n\n", ExitCode.INTERRUPTED),
        (("--non-interactive",), None, ExitCode.PROVISIONING),
    ],
    ids=["declined", "non-interactive"],
)
def test_a_name_only_plan_is_never_written_without_confirmation(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    args: tuple[str, ...],
    answer: str | None,
    exit_code: int,
) -> None:
    iface = _renamed_provisioned_node(runner, env, bus)

    result = invoke(runner, [*args, *_ARGS], env, input=answer)

    assert "Apply this plan to !deadbe01" in result.stderr
    assert result.exit_code == exit_code
    assert iface.user["shortName"] == "ZZ99"

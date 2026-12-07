"""``mesh admin bootstrap --ref X`` when the template already lists ``X`` (round 73 F1).

The quick start has the operator list ``ADMIN1`` in ``admin_nodes`` and then
run ``mesh admin bootstrap --ref ADMIN1``, which is what creates the
``ADMIN1_pub`` row. Resolving the template first refused that run, naming
the bootstrap itself as the fix. Now that one entry is left out of the run
while it has no ``Keys`` row; with nothing left, or with another entry
unregistered too (round 74 L1), the device's admin keys are kept, never
cleared.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.crypto import known_bad_keys
from meshprovision.crypto.keys import generate_keypair
from meshprovision.db import ods
from meshprovision.errors import ExitCode
from tests.e2e.conftest import FakeMeshInterface, db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_BOOTSTRAP = ["admin", "bootstrap", "--port", "/dev/ttyFAKE0", "--ref", "ADMIN1", "--yes"]
_NOTE = "admin_nodes entry ADMIN1 has no Keys row yet: this bootstrap registers it"


def _key_refs(env: dict[str, str]) -> set[str]:
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    return {row["key_ref"] for row in loaded.keys}


def test_bootstrap_of_the_only_listed_ref_registers_it_and_keeps_live_admin_keys(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1"]))
    held = generate_keypair().public
    iface = bus.use(FakeMeshInterface("aaaa0001"))
    iface.localNode.localConfig.security.admin_key.append(held)

    result = invoke(runner, _BOOTSTRAP, env)

    assert result.exit_code == 0, result.output
    assert _NOTE in result.stderr
    assert "this node's current admin keys are kept for this run only" in result.stderr
    assert "`mesh admin import <REF>=<BASE64>`" in result.stderr
    assert iface.admin_keys == (held,)
    assert {"ADMIN1_pub", "ADMIN1_priv"} <= _key_refs(env)

    # The note's warning holds: the next run plans admin_nodes as authority.
    again = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert again.exit_code == 0, again.output
    assert "not named in template.admin_nodes; it will be removed" in again.output
    assert held not in iface.admin_keys
    assert len(iface.admin_keys) == 1


def test_bootstrap_dry_run_of_the_only_listed_ref_plans_the_same_and_writes_nothing(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1"]))
    held = generate_keypair().public
    iface = bus.use(FakeMeshInterface("aaaa0001"))
    iface.localNode.localConfig.security.admin_key.append(held)
    before = db_fingerprint(Path(env["MESHPROVISION_DB_PATH"]))

    result = invoke(runner, [*_BOOTSTRAP, "--dry-run"], env)

    assert result.exit_code == 0, result.output
    assert _NOTE in result.stderr
    assert "not named in template.admin_nodes; it will be removed" not in result.output
    assert iface.admin_keys == (held,)
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before


def test_bootstrap_with_other_listed_admins_authorizes_those(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[]))
    bus.use(FakeMeshInterface("aaaa0002"))
    first = invoke(runner, [*_BOOTSTRAP[:-2], "ADMIN2", "--yes"], env)
    assert first.exit_code == 0, first.output

    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1", "ADMIN2"]))
    iface = bus.use(FakeMeshInterface("aaaa0001"))
    result = invoke(runner, _BOOTSTRAP, env)

    assert result.exit_code == 0, result.output
    assert "follow the other admin_nodes entries: ADMIN2" in result.stderr
    assert "Authorized on !aaaa0001: ADMIN2_pub" in result.stderr
    assert len(iface.admin_keys) == 1


def test_bootstrap_with_another_unregistered_listed_ref_leaves_admin_keys_alone(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    # Round 74 L1: refusing here named `--ref LAPTOP`, whose own bootstrap
    # refused naming ADMIN1. Neither may revoke: no list is planned at all.
    bus.use(FakeMeshInterface("aaaa0002"))
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=[]))
    first = invoke(runner, [*_BOOTSTRAP[:-2], "ADMIN2", "--yes"], env)
    assert first.exit_code == 0, first.output
    env["MESHPROVISION_TEMPLATE_PATH"] = str(
        write_template(admin_nodes=["ADMIN1", "ADMIN2", "LAPTOP"])
    )
    held = generate_keypair().public
    iface = bus.use(FakeMeshInterface("aaaa0001"))
    iface.localNode.localConfig.security.admin_key.append(held)

    result = invoke(runner, _BOOTSTRAP, env)

    assert result.exit_code == 0, result.output
    assert _NOTE in result.stderr
    assert "admin_nodes entries LAPTOP have no Keys row yet either" in result.stderr
    assert "run `mesh provision` on this node" in result.stderr
    assert "ADMIN2" not in result.stderr.split(_NOTE)[1].split("removed")[0]
    assert "will be removed" not in result.output
    assert iface.admin_keys == (held,)
    assert {"ADMIN1_pub", "ADMIN1_priv"} <= _key_refs(env)

    # LAPTOP's own bootstrap now gets past ADMIN1 and is not sent back to it.
    laptop = bus.use(FakeMeshInterface("aaaa0003"))
    second = invoke(runner, [*_BOOTSTRAP[:-2], "LAPTOP", "--yes"], env)
    assert second.exit_code == 0, second.output
    assert "follow the other admin_nodes entries: ADMIN1, ADMIN2" in second.stderr
    assert len(laptop.admin_keys) == 2

    # `mesh provision` itself still refuses an unresolved ref.
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1", "PHONE"]))
    bus.use(iface)
    before = db_fingerprint(Path(env["MESHPROVISION_DB_PATH"]))
    refused = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)
    assert refused.exit_code == int(ExitCode.PROVISIONING)
    assert "'PHONE' does not resolve" in refused.stderr
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before


@pytest.mark.parametrize("others", [["LAPTOP"], []], ids=["unregistered-other", "only-entry"])
def test_bootstrap_note_says_a_known_bad_live_admin_key_is_still_removed(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
    others: list[str],
) -> None:
    """Round 75 (r74-check): the note said "none removed" while the audit dropped this one."""
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1", *others]))
    held = generate_keypair().public
    iface = bus.use(FakeMeshInterface("aaaa0001"))
    security = iface.localNode.localConfig.security
    security.admin_key.extend([held, known_bad_keys.SMALL_ORDER_POINTS[0]])

    result = invoke(runner, _BOOTSTRAP, env)

    assert result.exit_code == 0, result.output
    assert "any key that fails the weak-key audit is still removed" in result.stderr
    assert iface.admin_keys == (held,)


def test_bootstrap_refuses_a_lockdown_while_another_listed_ref_is_unregistered(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(
        write_template(admin_nodes=["ADMIN1", "LAPTOP"], security={"is_managed": True})
    )
    iface = bus.use(FakeMeshInterface("aaaa0001"))
    before = db_fingerprint(Path(env["MESHPROVISION_DB_PATH"]))

    result = invoke(runner, [*_BOOTSTRAP, "--allow-lockdown"], env)

    assert result.exit_code == int(ExitCode.PROVISIONING)
    assert "LAPTOP have no Keys row yet either" in result.stderr
    assert "leave nobody able to administer it" in result.stderr
    assert _NOTE not in result.stderr
    assert not iface.security.is_managed
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before


def test_bootstrap_prints_no_note_before_a_later_refusal(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1"]))
    bus.use(FakeMeshInterface("aaaa0001"))
    before = db_fingerprint(Path(env["MESHPROVISION_DB_PATH"]))

    result = invoke(runner, [*_BOOTSTRAP, "--no-reconnect"], env)

    assert result.exit_code == int(ExitCode.PROVISIONING), result.output
    assert "--no-reconnect cannot verify a key regeneration" in result.stderr
    assert _NOTE not in result.stderr
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before


def test_bootstrap_refuses_a_lockdown_whose_only_admin_it_is_registering(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(
        write_template(admin_nodes=["ADMIN1"], security={"is_managed": True})
    )
    iface = bus.use(FakeMeshInterface("aaaa0001"))
    before = db_fingerprint(Path(env["MESHPROVISION_DB_PATH"]))

    result = invoke(runner, [*_BOOTSTRAP, "--allow-lockdown"], env)

    assert result.exit_code == int(ExitCode.PROVISIONING)
    assert "leave nobody able to administer it" in result.stderr
    assert "security.is_managed set to false" in result.stderr
    assert not iface.security.is_managed
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before

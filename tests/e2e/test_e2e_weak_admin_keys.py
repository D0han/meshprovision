"""fw28b B2: a template whose every admin_nodes key fails the weak-key audit is refused.

Before, the plan authorized none of them and revoked every other admin key the
device held, leaving the node with no admin key at all.
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.crypto import known_bad_keys
from meshprovision.db.keys import KeyRecord
from meshprovision.db.schema import KeyOrigin, KeyType
from tests.e2e.conftest import FakeMeshInterface, db_fingerprint, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_REPEATED_BYTE = b"\x5a" * 32
"""Fails the audit (a single repeated byte), but --allow-weak-admin-key may authorize it."""


def _seed(
    env: dict[str, str],
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
    material: dict[str, bytes],
) -> Path:
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=list(material)))
    return seed_db(
        keys=[
            KeyRecord.from_material(ref, KeyType.ADMIN_PUBLIC, value, origin=KeyOrigin.IMPORTED)
            for ref, value in material.items()
        ]
    )


def test_provision_refuses_before_touching_device_or_database(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
) -> None:
    path = _seed(env, seed_db, write_template, {"ADMIN1": _REPEATED_BYTE})
    before = db_fingerprint(path)
    iface = bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes"], env)

    assert result.exit_code == 5
    assert "Every admin_nodes key fails the weak-key audit" in result.stderr
    assert "ADMIN1_pub" in result.stderr
    assert "--allow-weak-admin-key" in result.stderr
    assert base64.b64encode(_REPEATED_BYTE).decode() not in result.stderr
    assert iface.localNode.written_sections == []
    assert db_fingerprint(path) == before


def test_dry_run_refuses_too(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
) -> None:
    _seed(env, seed_db, write_template, {"ADMIN1": _REPEATED_BYTE})
    bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(runner, ["provision", "--port", "/dev/ttyFAKE0", "--dry-run"], env)

    assert result.exit_code == 5


def test_allow_weak_admin_key_provisions_with_the_weak_key(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
) -> None:
    _seed(env, seed_db, write_template, {"ADMIN1": _REPEATED_BYTE})
    iface = bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(
        runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--allow-weak-admin-key"], env
    )

    assert result.exit_code == 0, result.stderr
    assert [bytes(k) for k in iface.localNode.localConfig.security.admin_key] == [_REPEATED_BYTE]


def test_a_small_order_key_is_refused_even_with_the_flag(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
) -> None:
    _seed(env, seed_db, write_template, {"ADMIN1": known_bad_keys.SMALL_ORDER_POINTS[3]})
    iface = bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(
        runner, ["provision", "--port", "/dev/ttyFAKE0", "--yes", "--allow-weak-admin-key"], env
    )

    assert result.exit_code == 5
    assert "no flag authorizes" in " ".join(result.stderr.split())
    assert iface.localNode.written_sections == []


def test_admin_bootstrap_refuses_when_its_other_entries_are_all_weak(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
) -> None:
    path = _seed(env, seed_db, write_template, {"ADMIN1": _REPEATED_BYTE})
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["NEW", "ADMIN1"]))
    before = db_fingerprint(path)
    iface = bus.use(FakeMeshInterface("deadbe01"))

    result = invoke(
        runner, ["admin", "bootstrap", "--port", "/dev/ttyFAKE0", "--ref", "NEW", "--yes"], env
    )

    assert result.exit_code == 5
    assert "ADMIN1_pub" in result.stderr
    assert iface.localNode.written_sections == []
    assert db_fingerprint(path) == before

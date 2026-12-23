"""After ``mesh db renumber``, what the template's ``admin_nodes`` says about the old id.

The template is read, never edited: when it names the old id the command
says exactly which file and what to change; when it loads and does not, it
says nothing; when it cannot be read, the general reminder stays.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, ManagementMode
from meshprovision.nodeid import NodeId, key_derived_id
from tests.e2e.conftest import invoke

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair

pytestmark = pytest.mark.e2e

_OLD: Final = NodeId.from_hex("cfa44f18")


def _seed(seed_db: Callable[..., Path], keypair: KeyPair) -> NodeId:
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    seed_db(
        nodes=[NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE)], keys=[pub, priv]
    )
    return key_derived_id(keypair.public)


def test_a_template_naming_the_old_id_is_named_with_what_to_change(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    write_template: Callable[..., Path],
) -> None:
    new = _seed(seed_db, keypair)
    template = write_template(admin_nodes=[_OLD.hex])
    before = template.read_bytes()
    env = {**env, "MESHPROVISION_TEMPLATE_PATH": str(template)}

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    text = " ".join(result.stderr.split())
    assert f"Template {template} names {_OLD.hex} in admin_nodes: change it to {new.hex}." in text
    assert "If your template's admin_nodes" not in text
    assert json.loads(result.stdout)["template_admin_nodes"] is True
    assert template.read_bytes() == before


def test_a_template_not_naming_the_old_id_gives_no_admin_nodes_line(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    write_template: Callable[..., Path],
) -> None:
    _seed(seed_db, keypair)
    env = {**env, "MESHPROVISION_TEMPLATE_PATH": str(write_template(admin_nodes=["ADMIN1"]))}

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert "admin_nodes" not in result.stderr
    assert json.loads(result.stdout)["template_admin_nodes"] is False


def test_a_template_that_does_not_load_keeps_the_general_reminder(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    tmp_path: Path,
) -> None:
    new = _seed(seed_db, keypair)
    broken = tmp_path / "broken.yaml"
    broken.write_text("admin_nodes: [unterminated\n", encoding="utf-8")
    env = {**env, "MESHPROVISION_TEMPLATE_PATH": str(broken)}

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    text = " ".join(result.stderr.split())
    assert f"Not using the template {broken}" in text
    assert f"If your template's admin_nodes names {_OLD.hex}, change it to {new.hex}." in text
    assert json.loads(result.stdout)["template_admin_nodes"] is None

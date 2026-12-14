"""``--discard-extra-content`` works on every write command, not just its help text (R82 T1-T6).

Each command passes the flag to ``open_database``; a command that dropped it
would refuse the file as if the flag were not given. The backup it takes
first never prunes an older one, names what goes, and is not taken at all
when the command is refused for another reason first.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import pytest

from meshprovision.crypto.keys import generate_keypair
from meshprovision.db import backups, fs_primitives, ods_read
from meshprovision.db.nodes import NodeRecord
from meshprovision.errors import AtomicWriteError
from tests.e2e.conftest import FakeMeshInterface, invoke
from tests.unit.conftest import add_ods_sheet

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e

_FLAG = "--discard-extra-content"
_PLACE = "Inventory.A1 (sheet 'Inventory', 1 cell(s))"
_PORT = ["--port", "/dev/ttyFAKE0"]


def _seed(seed_db: Callable[..., Path]) -> Path:
    path = seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    add_ods_sheet(path, "Inventory", [["antenna"]])
    return path


def _discarded(path: Path, stdout: str) -> None:
    """The JSON names the place and the backup, and the extra sheet is gone."""
    document = json.loads(stdout)
    assert document["discarded_extra_content"]["places"] == [_PLACE]
    assert Path(document["discarded_extra_content"]["backup"]).is_file()
    assert "Inventory" not in ods_read.read_raw(path).sheets


def test_adopt_discards_with_the_flag(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], bus: DeviceBus
) -> None:
    path = _seed(seed_db)
    bus.use(FakeMeshInterface("deadbe02"))

    result = invoke(runner, ["adopt", *_PORT, "--yes", "--json", _FLAG], env)

    assert result.exit_code == 0, result.stderr
    _discarded(path, result.stdout)


def test_db_renumber_discards_with_the_flag(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db)

    result = invoke(
        runner, ["db", "renumber", "deadbe01", "cafe0002", "--force", "--yes", "--json", _FLAG], env
    )

    assert result.exit_code == 0, result.stderr
    _discarded(path, result.stdout)


def test_admin_import_discards_with_the_flag(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db)
    public = generate_keypair().public_b64

    result = invoke(runner, ["admin", "import", f"ADMIN1={public}", "--json", _FLAG], env)

    assert result.exit_code == 0, result.stderr
    _discarded(path, result.stdout)


def test_admin_bootstrap_discards_with_the_flag(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    bus: DeviceBus,
    write_template: Callable[..., Path],
) -> None:
    path = _seed(seed_db)
    env["MESHPROVISION_TEMPLATE_PATH"] = str(write_template(admin_nodes=["ADMIN1"]))
    bus.use(FakeMeshInterface("aaaa0001"))

    result = invoke(runner, ["admin", "bootstrap", *_PORT, "--ref", "ADMIN1", "--yes", _FLAG], env)

    assert result.exit_code == 0, result.stderr
    assert "Inventory" not in ods_read.read_raw(path).sheets
    assert _PLACE in " ".join(result.stderr.split())


def test_the_discard_backup_keeps_every_older_backup_and_names_what_goes(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    """T1: retention 0 -- the backup never prunes; T5: the warning lists the places."""
    path = _seed(seed_db)
    older = [backups.create_backup(path, retention=0) for _ in range(3)]
    assert all(info is not None for info in older)

    result = invoke(runner, ["db", "forget", "deadbe01", "--yes", _FLAG], env)

    assert result.exit_code == 0, result.stderr
    for info in older:
        assert info is not None
        assert info.path.is_file()
    assert f"holds content mesh does not keep: {_PLACE}." in " ".join(result.stderr.split())


def test_a_command_refused_before_its_save_takes_no_discard_backup(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """T6: the unwritable-directory checks come before the discard backup."""
    path = _seed(seed_db)
    before = backups.list_backups(path)

    def _unwritable(*_args: object, path: str, **_kwargs: object) -> NoReturn:
        raise AtomicWriteError("Cannot write to the directory; nothing was changed.", path=path)

    monkeypatch.setattr(fs_primitives, "refuse_unwritable_dir", _unwritable)
    result = invoke(runner, ["db", "forget", "deadbe01", "--yes", _FLAG], env)

    assert result.exit_code != 0
    assert "Cannot write to the directory" in result.stderr
    assert backups.list_backups(path) == before

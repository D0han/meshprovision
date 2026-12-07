"""A command a hint names carries the file options this invocation was given.

Run literally, a bare ``mesh db restore --known-good`` from a run with
``--db-path ex.ods`` would restore the default database instead; each
hint below must name the same ``--db-path``/``--template-path``.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from meshprovision.db import backups
from meshprovision.db.nodes import NodeRecord
from tests.conftest import WIDE_TERMINAL_COLUMNS
from tests.e2e.conftest import FakeMeshInterface, invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair
    from tests.e2e.conftest import DeviceBus

pytestmark = pytest.mark.e2e


def _without_db_path(env: dict[str, str]) -> dict[str, str]:
    return {key: value for key, value in env.items() if key != "MESHPROVISION_DB_PATH"}


def test_a_missing_database_hint_names_its_db_path(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    missing = tmp_path / "missing.ods"

    result = invoke(runner, ["--db-path", str(missing), "db", "verify"], _without_db_path(env))

    assert result.exit_code != 0
    assert f"`mesh --db-path {missing} init`" in result.stderr


def test_a_known_good_restore_hint_names_its_db_path(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    other = _without_db_path(env)
    assert invoke(runner, ["--db-path", str(db_path), "db", "verify"], other).exit_code == 0
    db_path.write_bytes(b"not a zip file at all")

    result = invoke(runner, ["--db-path", str(db_path), "db", "verify"], other)

    assert result.exit_code == 4
    assert f"mesh --db-path {db_path} db restore --known-good" in result.stderr


def test_a_failed_restore_hint_lists_the_backups_of_its_db_path(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    bad_backup = tmp_path / "not-an-ods-file.ods"
    bad_backup.write_text("not a zip file", encoding="utf-8")

    result = invoke(
        runner,
        ["--db-path", str(db_path), "db", "restore", str(bad_backup), "--yes"],
        _without_db_path(env),
    )

    assert result.exit_code == 4
    assert f"`mesh --db-path {db_path} db backup --list`" in " ".join(result.stderr.split())


def test_init_next_steps_name_its_db_path(runner: CliRunner, tmp_path: Path) -> None:
    database = tmp_path / "fleet.ods"
    env = {"COLUMNS": WIDE_TERMINAL_COLUMNS, "NO_COLOR": "1"}

    result = invoke(
        runner,
        ["--db-path", str(database), "init", "--yes", "--contact", "d0hanzibi+ops@gmail.com"],
        env,
    )

    assert result.exit_code == 0, result.output
    assert f"mesh --db-path {database} db verify" in result.stderr
    assert f"mesh --db-path {database} template validate" in result.stderr


def test_a_missing_template_hint_names_its_template_path(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    missing = tmp_path / "nope.yaml"
    env = {key: value for key, value in env.items() if key != "MESHPROVISION_TEMPLATE_PATH"}

    result = invoke(runner, ["--template-path", str(missing), "template", "validate"], env)

    assert result.exit_code == 2
    assert f"`mesh --template-path {missing} init`" in result.stderr


def test_a_path_from_the_environment_is_not_repeated(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    env = {**env, "MESHPROVISION_DB_PATH": str(tmp_path / "missing.ods")}

    result = invoke(runner, ["db", "verify"], env)

    assert result.exit_code != 0
    assert "Run `mesh init` to create an empty database" in result.stderr


def test_a_missing_env_file_hint_quotes_its_path(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    missing = tmp_path / "my env"

    result = invoke(runner, ["--env-file", str(missing), "db", "verify"], env)

    assert result.exit_code == 2
    assert f"`mesh --env-file '{missing}' init`" in result.stderr


def test_a_missing_database_path_with_a_colon_code_prints_verbatim(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    # Rich would print `site:ab:1` as `site` + an emoji + `1`, in the error
    # and in the command the hint asks the operator to copy.
    missing = tmp_path / "site:ab:1.ods"

    result = invoke(runner, ["--db-path", str(missing), "db", "verify"], _without_db_path(env))

    assert result.exit_code == 4
    assert f"Node database not found: {missing}" in result.stderr
    assert f"`mesh --db-path {missing} init`" in result.stderr


def test_an_unverified_known_good_hint_names_its_db_path_and_quotes_the_copy(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path
) -> None:
    seeded = seed_db(nodes=[NodeRecord(node_id="deadbe01", short_name="MT00", region="EU_868")])
    db_path = tmp_path / "my fleet" / "fleet2.ods"
    db_path.parent.mkdir()
    db_path.write_bytes(seeded.read_bytes())
    other = _without_db_path(env)
    assert invoke(runner, ["--db-path", str(db_path), "db", "verify"], other).exit_code == 0
    copy = backups.backup_dir_for(db_path) / "fleet2.known-good.ods"
    copy.with_suffix(".json").unlink()  # a copy left by an older version: unverified
    db_path.write_bytes(b"not a zip file at all")

    result = invoke(
        runner, ["--db-path", str(db_path), "db", "restore", "--known-good", "--yes"], other
    )

    assert result.exit_code == 4
    assert (
        f"`mesh --db-path {shlex.quote(str(db_path))} db restore {shlex.quote(str(copy))}`"
        in result.stderr
    )


def test_an_admin_key_import_line_names_its_db_path(
    runner: CliRunner,
    env: dict[str, str],
    bus: DeviceBus,
    keypair_factory: Callable[[], KeyPair],
) -> None:
    db_path = Path(env["MESHPROVISION_DB_PATH"])
    iface = bus.use(FakeMeshInterface("deadbe01"))
    iface.localNode.localConfig.security.admin_key.append(keypair_factory().public)

    result = invoke(
        runner,
        [
            *("--db-path", str(db_path), "adopt", "--port", "/dev/ttyFAKE0"),
            *("--dry-run", "--show-admin-keys"),
        ],
        _without_db_path(env),
    )

    assert result.exit_code == 0
    assert f"`mesh --db-path {db_path} admin import <REF>=" in result.stderr


def test_an_admin_import_usage_hint_names_its_db_path(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    db_path = seed_db(nodes=[])

    result = invoke(
        runner, ["--db-path", str(db_path), "admin", "import", "ADMIN1"], _without_db_path(env)
    )

    assert result.exit_code != 0
    assert f"`mesh --db-path {db_path} admin import ADMIN1=<base64 public key>`" in result.stderr

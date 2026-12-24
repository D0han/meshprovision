"""A renumbered node keeps its ``mesh health`` history, end to end.

``mesh db renumber`` (and ``mesh provision`` after a firmware 2.8 renumber)
re-files the history under the new id, so ``mesh status --detail full``
still shows its metrics and uptime: a history the new id already has is
kept, and a failed move only warns.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import TYPE_CHECKING, Final

import pytest

from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyOrigin, ManagementMode
from meshprovision.health import store as store_module
from meshprovision.health.history import NodeHistory, TelemetryPoint
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.nodeid import NodeId, key_derived_id
from tests.e2e.conftest import invoke

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner

    from meshprovision.crypto.keys import KeyPair

pytestmark = pytest.mark.e2e

_OLD: Final = NodeId.from_hex("cfa44f18")


def _store(env: dict[str, str]) -> HistoryStore:
    return HistoryStore(Path(env["MESHPROVISION_CACHE_DIR"]) / HISTORY_DIRNAME)


def _history(node: NodeId) -> NodeHistory:
    now = time.time()
    return NodeHistory(
        node=node,
        fetched_at=now - 60,
        last_heard=now - 120,
        telemetry=(TelemetryPoint(now - 3600, 90, 4.26, 3.2, 0.1),),
    )


def _seed(seed_db: Callable[..., Path], env: dict[str, str], keypair: KeyPair) -> NodeId:
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    seed_db(
        nodes=[NodeRecord(node_id=_OLD.hex, short_name="D0h4", management=ManagementMode.TEMPLATE)],
        keys=[pub, priv],
    )
    _store(env).update(_OLD, lambda _stored: _history(_OLD))
    return key_derived_id(keypair.public)


def test_renumber_moves_the_health_history_to_the_new_id(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    new = _seed(seed_db, env, keypair)
    store = _store(env)
    kept = store.load(_OLD)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert f"Health history moved to {new.display}." in result.stderr
    assert json.loads(result.stdout)["health_history"] == "moved"
    assert not store.path_for(_OLD).exists()
    assert store.load(new).telemetry == kept.telemetry
    assert store.load(new).node == new


def test_a_history_the_new_id_already_has_is_kept_and_the_old_one_left(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    new = _seed(seed_db, env, keypair)
    store = _store(env)
    theirs = NodeHistory(node=new, fetched_at=time.time() - 30)
    store.update(new, lambda _stored: theirs)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["health_history"] == "kept"
    text = " ".join(result.stderr.split())
    assert f"{new.display} already has a health history, so it is kept" in text
    assert str(store.path_for(_OLD)) in text
    assert store.load(new).telemetry == ()
    assert store.load(_OLD).telemetry != ()


def test_a_history_that_cannot_be_moved_warns_and_the_renumber_stands(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    new = _seed(seed_db, env, keypair)
    monkeypatch.setattr(store_module, "create_json", lambda *_args, **_kwargs: False)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert f"Renumbered {_OLD.display} to {new.display}." in result.stderr
    assert json.loads(result.stdout)["health_history"] == "failed"
    text = " ".join(result.stderr.split())
    assert f"The health history of {_OLD.display} could not be moved to {new.display}" in text
    assert _store(env).path_for(_OLD).exists()


def test_a_history_that_cannot_be_read_warns_and_the_renumber_stands(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs87 D87-3: an oversized history file is said, not silently left behind."""
    new = _seed(seed_db, env, keypair)
    old_file = _store(env).path_for(_OLD)
    old_file.write_bytes(b" " * (store_module.HISTORY_MAX_FILE_BYTES + 1))

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["health_history"] == "failed"
    text = " ".join(result.stderr.split())
    assert f"The health history of {_OLD.display} could not be moved to {new.display}" in text
    assert old_file.exists()


def test_an_untrusted_cache_directory_is_not_touched_and_the_renumber_stands(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    keypair: KeyPair,
    tmp_path: Path,
) -> None:
    """rs87 D87-1: a cache others can write may hold a planted ``health`` symlink."""
    new = _seed(seed_db, env, keypair)
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (cache / HISTORY_DIRNAME).rename(elsewhere / HISTORY_DIRNAME)
    (cache / HISTORY_DIRNAME).symlink_to(elsewhere / HISTORY_DIRNAME)
    planted = HistoryStore(elsewhere / HISTORY_DIRNAME)
    cache.chmod(0o777)

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert f"Renumbered {_OLD.display} to {new.display}." in result.stderr
    text = " ".join(result.stderr.split())
    assert (
        f"The health history and region memo entry of {_OLD.display} were not moved to "
        f"{new.display}: Refusing to use the cache directory"
    ) in text
    assert "Health history moved" not in text
    assert json.loads(result.stdout)["health_history"] is None
    assert planted.path_for(_OLD).exists()
    assert not planted.path_for(new).exists()


def test_without_a_history_there_is_nothing_to_say(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    seed_db(
        nodes=[NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE)], keys=[pub, priv]
    )

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes", "--json"], env)

    assert result.exit_code == 0, result.stderr
    assert json.loads(result.stdout)["health_history"] is None
    assert "health history" not in result.stderr.lower()


def test_a_missing_cache_directory_is_left_missing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], keypair: KeyPair
) -> None:
    """rs88 D88-2: nothing to move, so the renumber does not create the cache directory."""
    pub, priv = KeyRecord.for_keypair(_OLD.hex, keypair, origin=KeyOrigin.GENERATED)
    seed_db(
        nodes=[NodeRecord(node_id=_OLD.hex, management=ManagementMode.TEMPLATE)], keys=[pub, priv]
    )
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    assert not cache.exists()

    result = invoke(runner, ["db", "renumber", _OLD.hex, "--yes"], env)

    assert result.exit_code == 0, result.stderr
    assert not cache.exists()

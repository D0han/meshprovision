"""``mesh dm record``, and what ``mesh dm listen`` writes to the database by itself."""

from __future__ import annotations

import base64
import json
import os
import signal
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.cli import dm_record, recording
from meshprovision.db import locking, ods
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord, NodeRepository
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import ExitCode
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon, text_packet
from tests.unit.conftest import add_ods_sheet

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result
    from meshtastic.protobuf import mesh_pb2

pytestmark = pytest.mark.e2e

_OLD = "2.8.3.2611010000"
_NEW = "2.8.4.2612281054"
_BUILD = "rak4631-tiny-router"
_FW = f"FW {_NEW} @b91ac37 {_BUILD}"
_KEY = bytes(range(1, 33))
_OTHER_KEY = bytes(range(2, 34))
_LINE = f"recorded: Hilltop firmware {_OLD} -> {_NEW}"


@pytest.fixture
def cache(env: dict[str, str]) -> Path:
    path = Path(env["MESHPROVISION_CACHE_DIR"])
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


@pytest.fixture
def seed(seed_db: Callable[..., Path]) -> Callable[..., Path]:
    def _seed(*others: NodeRecord, has_key: bool = True, **changes: Any) -> Path:
        row = {
            "node_id": "deadbe01",
            "long_name": "Hilltop",
            "firmware_version": _OLD,
            "build_env": _BUILD,
            "management": ManagementMode.TEMPLATE,
            "last_updated_ts": datetime.now(tz=UTC) - timedelta(days=3),
            "notes": "kept",
        }
        key = KeyRecord(
            key_ref=ref_for("deadbe01", KeyType.ADMIN_PUBLIC),
            owner_node_id="deadbe01",
            key_type=KeyType.ADMIN_PUBLIC,
            key_value=base64.b64encode(_KEY).decode("ascii"),
        )
        return seed_db(
            nodes=[NodeRecord(**{**row, **changes}), *others], keys=[key] if has_key else []
        )

    return _seed


@pytest.fixture
def listen(
    runner: CliRunner, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Result]:
    def _run(
        *texts: str, key: bytes = _KEY, options: tuple[str, ...] = (), other: str = ""
    ) -> Result:
        def _packets() -> list[mesh_pb2.MeshPacket]:  # dated when they are sent
            sent = [text_packet(text, key=key) for text in texts]
            return [*sent, *([text_packet(other, sender=0xDEADBE02)] if other else [])]

        FakeDaemon(packets=_packets).install(monkeypatch)
        argv = ["dm", "listen", "--gateway", "deadbe0a", "--host", "192.0.2.1", "--for", "1s"]
        return invoke(runner, [*argv, *options], env)

    return _run


def _version(path: Path) -> str:
    [row] = [row for row in ods.load_database(path).nodes if row["node_id"] == "deadbe01"]
    return NodeRecord.from_row(row).firmware_version


def _answer(cache: Path, *parts: str, hours: float = 1.0) -> str:
    then = datetime.now(tz=UTC) - timedelta(hours=hours)
    store = ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then)
    return store.add(NodeId.from_hex("deadbe01"), DmCommand.VER, parts or (_FW,)).id


# --- listen -----------------------------------------------------------------------


def test_listening_updates_the_row(
    seed: Callable[..., Path], listen: Callable[..., Result]
) -> None:
    path = seed()

    result = listen(_FW)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _LINE in result.stderr.splitlines()
    assert _version(path) == _NEW


@pytest.mark.parametrize("by_env", [False, True])
def test_listening_leaves_the_row_alone_when_told_to(
    seed: Callable[..., Path], listen: Callable[..., Result], env: dict[str, str], by_env: bool
) -> None:
    before = db_fingerprint(seed())
    if by_env:
        env["MESHPROVISION_NO_AUTO_RECORD"] = "1"

    result = listen(_FW, options=() if by_env else ("--no-record",))

    assert "Stored 1 reply(s)" in result.stderr
    assert "recorded" not in result.stderr
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before


@pytest.mark.parametrize(
    ("row", "key", "said"),
    [
        ({}, _OTHER_KEY, "encrypted with another key than the recorded one"),
        ({"has_key": False}, _KEY, "not recorded (no key shows that Hilltop sent it); run"),
        ({"archived_at": datetime(2026, 1, 1, tzinfo=UTC)}, _KEY, "(Hilltop is archived)"),
        (
            {"last_updated_ts": datetime.now(tz=UTC) + timedelta(hours=1)},
            _KEY,
            "(the row of Hilltop was updated later than the reply was stored)",
        ),
    ],
)
def test_a_reply_that_may_not_be_trusted_changes_nothing(
    seed: Callable[..., Path],
    listen: Callable[..., Result],
    row: dict[str, Any],
    key: bytes,
    said: str,
) -> None:
    path = seed(**row)
    before = db_fingerprint(path)

    result = listen(_FW, key=key)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert said in result.stderr
    assert db_fingerprint(path) == before


def test_a_key_replaced_while_listening_counts(
    seed: Callable[..., Path], listen: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key the packet was checked with is the one from when listening began."""
    path = seed()
    monkeypatch.setattr("meshprovision.dm.listen.ignore_reason", lambda *_, **__: None)
    monkeypatch.setattr(
        "meshprovision.cli.dm_listen.record_reply",
        lambda *args, **more: dm_record.record_reply(*args, **{**more, "sender_key": _OTHER_KEY}),
    )

    result = listen(_FW)

    assert "it came under another key than the one recorded for Hilltop" in result.stderr
    assert _version(path) == _OLD


def test_a_busy_database_does_not_end_listening(
    seed: Callable[..., Path],
    listen: Callable[..., Result],
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = seed()
    monkeypatch.setattr(recording, "LOCK_SECONDS", 0.1)

    with locking.exclusive_lock(path, timeout=1):
        result = listen(_FW)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "not recorded (database busy); run `mesh dm record deadbe01`" in result.stderr
    assert "Stored 1 reply(s)" in result.stderr
    assert (
        len(ReplyStore(cache / REPLIES_DIRNAME).of_node(NodeId.from_hex("deadbe01")).replies) == 1
    )
    assert _version(path) == _OLD


@pytest.mark.parametrize("other", ["any text", _FW])
def test_a_signal_while_the_database_is_busy_loses_no_reply(
    seed: Callable[..., Path],
    listen: Callable[..., Result],
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
    other: str,
) -> None:
    path = seed(NodeRecord(node_id="deadbe02"))
    is_waiting = threading.Event()
    lock = ods.OdsDatabase.lock

    def _lock(self: ods.OdsDatabase, *, timeout: float | None = None) -> None:
        is_waiting.set()
        try:
            lock(self, timeout=timeout)
        finally:
            is_waiting.clear()

    def _kill() -> None:
        # Only during the wait for the lock: at any other time it would end pytest.
        if is_waiting.wait(20):
            threading.Event().wait(0.3)
            if is_waiting.is_set():
                os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(ods.OdsDatabase, "lock", _lock)
    killer = threading.Thread(target=_kill)
    killer.start()
    with locking.exclusive_lock(path, timeout=1):
        result = listen(_FW, other=other)
    killer.join()

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    store = ReplyStore(cache / REPLIES_DIRNAME)
    for node, text in (("deadbe01", _FW), ("deadbe02", other)):
        assert [r.parts for r in store.of_node(NodeId.from_hex(node)).replies] == [(text,)]
        is_named = f"run `mesh dm record {node}`" in result.stderr
        assert is_named == (text == _FW)
    assert "Stored 2 reply(s)" in result.stderr
    assert _version(path) == _OLD


def test_an_interrupt_while_the_last_replies_are_stored_loses_none(
    seed: Callable[..., Path],
    listen: Callable[..., Result],
    cache: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = seed(NodeRecord(node_id="deadbe02"))
    add, calls = ReplyStore.add, []

    def _add(self: ReplyStore, *args: Any) -> Any:
        calls.append(args)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return add(self, *args)

    monkeypatch.setattr(ReplyStore, "add", _add)

    result = listen(_FW, other="any text")

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    store = ReplyStore(cache / REPLIES_DIRNAME)
    for node in ("deadbe01", "deadbe02"):
        assert len(store.of_node(NodeId.from_hex(node)).replies) == 1
    assert _version(path) == _NEW


@pytest.mark.parametrize("moment", ["read", "save"])
def test_a_database_that_breaks_or_changes_meanwhile_does_not_end_listening(
    seed: Callable[..., Path],
    listen: Callable[..., Result],
    monkeypatch: pytest.MonkeyPatch,
    moment: str,
) -> None:
    path = seed()
    real = dm_record.record_reply

    upsert = NodeRepository.upsert

    def _edited(self: NodeRepository, node: NodeRecord, **more: Any) -> NodeRecord:
        seed(notes="typed by hand meanwhile")
        return upsert(self, node, **more)

    def _record(*args: Any, **more: Any) -> dm_record.Recorded:
        if moment == "read":
            path.write_bytes(b"no spreadsheet")
        else:
            monkeypatch.setattr(NodeRepository, "upsert", _edited)
        return real(*args, **more)

    monkeypatch.setattr("meshprovision.cli.dm_listen.record_reply", _record)

    result = listen(_FW)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "not recorded (" in result.stderr
    assert "run `mesh dm record deadbe01`" in result.stderr
    assert "Stored 1 reply(s)" in result.stderr
    if moment == "save":
        [row] = ods.load_database(path).nodes
        assert (row["notes"], row["firmware_version"]) == ("typed by hand meanwhile", _OLD)


def test_the_row_is_judged_again_under_the_lock(
    seed: Callable[..., Path], listen: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody archives the node between the look and the save."""
    path = seed()
    real = ods.OdsDatabase.lock

    def _lock(self: ods.OdsDatabase, *, timeout: float | None = None) -> None:
        seed(archived_at=datetime.now(tz=UTC))
        real(self, timeout=timeout)

    monkeypatch.setattr(ods.OdsDatabase, "lock", _lock)

    result = listen(_FW)

    assert "not recorded (Hilltop is archived)" in result.stderr
    assert _version(path) == _OLD


def test_a_node_that_is_only_observed_is_named_as_such(
    seed: Callable[..., Path], listen: Callable[..., Result]
) -> None:
    seed(management=ManagementMode.OBSERVED)

    assert f"recorded: Hilltop (only observed) firmware {_OLD} -> {_NEW}" in listen(_FW).stderr


# --- record -----------------------------------------------------------------------


@pytest.fixture
def record(runner: CliRunner, env: dict[str, str]) -> Callable[..., Result]:
    return lambda *options: invoke(runner, ["dm", "record", "deadbe01", *options], env)


def test_record_shows_the_change_first_and_writes_it_then(
    seed: Callable[..., Path], cache: Path, record: Callable[..., Result]
) -> None:
    path = seed()
    before = db_fingerprint(path)
    _answer(cache, f"FW {_OLD} @b91ac37 other", hours=2)
    newest = _answer(cache)

    dry = record("--dry-run")
    assert dry.exit_code == ExitCode.OK, dry.stderr
    assert f"would {_LINE.replace('recorded', 'record')}" in dry.stderr.splitlines()
    assert db_fingerprint(path) == before

    written = record("--json")
    assert _LINE in written.stderr.splitlines()
    assert json.loads(written.stdout) == {
        "id": newest,
        "node_id": "deadbe01",
        "dry_run": False,
        "stated": {"firmware_version": _NEW, "build_env": _BUILD},
        "changed": ["firmware_version"],
        "discarded_extra_content": None,
    }
    [row] = ods.load_database(path).nodes
    assert (row["firmware_version"], row["notes"]) == (_NEW, "kept")

    again = record()
    assert again.exit_code == ExitCode.OK
    assert "The database already has what Hilltop answered" in again.stderr


@pytest.mark.parametrize(
    ("row", "hours", "code", "said"),
    [
        ({}, None, ExitCode.CONFIG, "No stored reply of !deadbe01 states what it runs"),
        ({}, -5, ExitCode.CONFIG, "No stored reply of !deadbe01 states what it runs"),
        ({}, 100, ExitCode.CONFIG, "was updated later than the reply was stored"),
        ({"node_id": "deadbe02"}, 1, ExitCode.DATASOURCE, "not found in database"),
        ({"node_id": "deadbe02"}, None, ExitCode.DATASOURCE, "Did you mean deadbe02 (Hilltop)?"),
        (
            {"archived_at": datetime(2026, 1, 1, tzinfo=UTC)},
            None,
            ExitCode.PROVISIONING,
            "archived",
        ),
        ({"archived_at": datetime(2026, 1, 1, tzinfo=UTC)}, 1, ExitCode.PROVISIONING, "archived"),
    ],
)
@pytest.mark.parametrize("options", [(), ("--dry-run",)])
def test_record_refuses_with_the_usual_exit_codes(
    seed: Callable[..., Path],
    cache: Path,
    record: Callable[..., Result],
    row: dict[str, Any],
    hours: float | None,
    code: ExitCode,
    said: str,
    options: tuple[str, ...],
) -> None:
    path = seed(**row)
    before = db_fingerprint(path)
    if hours is not None:
        _answer(cache, hours=hours)

    result = record(*options)

    assert result.exit_code == code, result.stderr
    assert said in result.stderr
    assert db_fingerprint(path) == before


@pytest.mark.parametrize(
    ("has_key", "command", "parts", "doubt"),
    [
        (False, None, (_FW,), "Nothing proves that Hilltop sent it"),
        (True, None, (_FW,), None),
        (False, DmCommand.VER, (_FW,), None),
        (True, DmCommand.VER, (_FW, "BAT 87%"), "mesh cannot read all of it"),
    ],
)
@pytest.mark.parametrize("options", [(), ("--dry-run",)])
def test_record_says_what_is_doubtful_about_the_reply(
    seed: Callable[..., Path],
    cache: Path,
    record: Callable[..., Result],
    has_key: bool,
    command: DmCommand | None,
    parts: tuple[str, ...],
    doubt: str | None,
    options: tuple[str, ...],
) -> None:
    seed(has_key=has_key)
    then = datetime.now(tz=UTC) - timedelta(hours=1)
    ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then).add(
        NodeId.from_hex("deadbe01"), command, parts
    )

    result = record(*options)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert f"firmware {_OLD} -> {_NEW}" in result.stderr
    for text in ("Nothing proves that Hilltop sent it", "mesh cannot read all of it"):
        assert (text in result.stderr) == (text == doubt)


def test_record_reports_a_locked_database_and_extra_content_as_errors(
    seed: Callable[..., Path], cache: Path, env: dict[str, str], record: Callable[..., Result]
) -> None:
    path = seed()
    _answer(cache)
    env["MESHPROVISION_LOCK_TIMEOUT"] = "0"
    with locking.exclusive_lock(path):
        assert record().exit_code == ExitCode.DB
        assert record("--dry-run").exit_code == ExitCode.OK  # only reads
    add_ods_sheet(path, "Inventory", [["antenna"]])
    assert record().exit_code == ExitCode.DB
    assert _version(path) == _OLD
    assert record("--discard-extra-content").exit_code == ExitCode.OK
    assert _version(path) == _NEW

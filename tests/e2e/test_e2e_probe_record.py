"""What ``mesh probe`` writes to the database, against the fakes of ``test_e2e_probe.py``."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import pytest
from meshtastic.protobuf import mesh_pb2
from pydantic import SecretStr

from meshprovision.cli.recording import Judged, _file_key
from meshprovision.db import locking, ods_write
from meshprovision.db.keys import KeyRecord, KeyRepository
from meshprovision.db.nodes import NodeRecord, NodeRepository
from meshprovision.db.ods import OdsDatabase
from meshprovision.db.schema import KeyOrigin, KeyType, ManagementMode
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.errors import ExitCode
from meshprovision.learn.decide import Trust
from meshprovision.learn.journal import JOURNAL_FILENAME as LEARNED
from meshprovision.learn.journal import Entry, EntryKind, append_entries, database_name
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.test_e2e_dm_transmit import _GATEWAY_KEY, _OTHER_KEY, _TARGET_KEY, _settings
from tests.e2e.test_e2e_probe import (
    _METRICS,
    _NOBODY,
    _POSITION,
    _USER,
    _answer,
    _daemon,
    _document,
    _seed,
    _short_waits,  # noqa: F401  # applies here too
    _silent,
)
from tests.e2e.test_e2e_probe_version import _FORK
from tests.hint_lines import next_commands, require_runnable

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

    from tests.e2e.fake_daemon import FakeDaemon

pytestmark = pytest.mark.e2e

_STRONG, _STRONGER = (hashlib.sha256(word).digest() for word in (b"one", b"two"))
_OLD: dict[str, Any] = {
    "long_name": "Old hill",
    "role": "ROUTER",
    "gps_lat": None,
    "gps_lon": None,
    "notes": "ask first",
    "fleet": "south",
}


@pytest.fixture
def probe(
    runner: CliRunner, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Result]:
    def _run(daemon: FakeDaemon, *options: str, **more: str) -> Result:
        (Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME).unlink(missing_ok=True)
        daemon.install(monkeypatch)
        argv = ["probe", "deadbe01", "--gateway", "deadbe0a", "--host", "192.0.2.1", "--transmit"]
        result = invoke(runner, [*argv, *options], {**env, **more})
        for key in (_GATEWAY_KEY, _TARGET_KEY, _OTHER_KEY, _STRONG, _STRONGER):
            for shown in (base64.b64encode(key).decode(), key.hex()):
                assert shown not in result.output
                assert all(shown not in line for line in _lines(env))
        return result

    return _run


def _db(path: Path) -> OdsDatabase:
    db = OdsDatabase(path)
    db.load()
    return db


def _row(path: Path, node: str = "deadbe01") -> NodeRecord:
    return NodeRepository(_db(path)).get(node)


def _key(path: Path, ref: str = "deadbe01_pub") -> KeyRecord | None:
    return KeyRepository(_db(path)).find(ref)


def _lines(env: dict[str, str]) -> list[str]:
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / LEARNED
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def _noted(env: dict[str, str]) -> dict[str, tuple[str, str, str, str]]:
    entries = [json.loads(line) for line in _lines(env)]
    return {e["column"]: (e["before"], e["after"], e["source"], e["proof"]) for e in entries}


def _user(**changes: Any) -> Callable[[mesh_pb2.MeshPacket], list[mesh_pb2.FromRadio]]:
    user = mesh_pb2.User()
    user.CopyFrom(_USER)
    for name, value in changes.items():
        setattr(user, name, value)
    return lambda request: [_answer(request, user)]


# --- what is written ---------------------------------------------------------------------


def test_the_answers_replace_what_differs_and_nothing_else(
    probe: Callable[..., Result], env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    before = _row(path)

    result = probe(_daemon())

    assert result.exit_code == ExitCode.OK, result.stderr
    changed = {"long_name": "Hilltop", "role": "CLIENT", "gps_lat": 50.1234567}
    changed["gps_lon"] = 20.1234567
    after = _row(path)
    assert after == before.with_updates(**changed)
    assert after.last_updated_ts is None  # nobody said what it runs
    assert "recorded: Old hill (only observed) long name Old hill -> Hilltop (probe " in (
        result.stderr
    )
    assert "latitude (empty) -> 50.1234567 (probe " in result.stderr
    assert ", channel key only)" in result.stderr
    assert "not written" not in result.stderr
    assert _noted(env) == {
        "long_name": ("Old hill", "Hilltop", "probe", "channel"),
        "role": ("ROUTER", "CLIENT", "probe", "channel"),
        "gps_lat": ("", "50.1234567", "probe", "channel"),
        "gps_lon": ("", "20.1234567", "probe", "channel"),
    }
    commands = next_commands(result.stderr)
    assert "mesh db learned" in commands
    for command in commands:
        require_runnable(command)


def test_a_second_probe_finds_nothing_to_write(
    probe: Callable[..., Result], env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    probe(_daemon())
    before, lines = db_fingerprint(path), _lines(env)

    result = probe(_daemon())

    assert "Nothing it answered differs from the database." in result.stderr
    assert (db_fingerprint(path), _lines(env)) == (before, lines)
    assert "mesh db learned" not in next_commands(result.stderr)


def test_the_document_names_what_was_written_in_new_last_keys(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db, long_name="Old hill")

    document = _document(probe(_daemon(), "--json"))

    assert list(document)[-5:] == ["differs", "reply_id", "recorded", "not_recorded", "left_out"]
    assert [(d["column"], d["recorded"]) for d in document["differs"]] == [
        ("long_name", "Old hill")
    ]
    [entry] = document["recorded"]
    assert datetime.fromisoformat(entry.pop("observed_at")) <= datetime.now(tz=UTC)
    assert entry == {
        "node_id": "deadbe01",
        "column": "long_name",
        "before": "Old hill",
        "after": "Hilltop",
        "is_older": False,
        "source": "probe",
        "trust": "channel",
    }
    assert (document["not_recorded"], document["left_out"]) == (None, [])


def test_the_answer_to_ver_goes_along_and_dates_the_row(
    probe: Callable[..., Result], env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **{**_FORK, "long_name": "Old hill"})
    start = datetime.now(tz=UTC) - timedelta(seconds=2)

    result = probe(_daemon())

    row = _row(path)
    assert row.firmware_version == "2.8.4.2612262108"
    assert (row.build_env, row.bootloader_version) == ("seeed_solar-tiny-router-gps", "2.6.3")
    assert row.long_name == "Hilltop"
    assert row.last_updated_ts is not None
    assert row.last_updated_ts >= start
    assert _noted(env)["firmware_version"][2:] == ("probe", "key")
    assert ", its key)" in result.stderr
    commands = next_commands(result.stderr)
    assert not [command for command in commands if "dm record" in command]
    for command in commands:
        require_runnable(command)


def test_mesh_learned_shows_the_source_and_the_proof(
    probe: Callable[..., Result],
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
) -> None:
    _seed(seed_db, long_name="Old hill")
    probe(_daemon())

    text = invoke(runner, ["db", "learned"], env)
    [entry] = json.loads(invoke(runner, ["db", "learned", "--json"], env).stdout)["recorded"]

    assert "long name Old hill -> Hilltop (probe " in text.stderr
    assert "channel key only)" in text.stderr
    assert (entry["source"], entry["proof"]) == ("probe", "channel")


def test_a_recorded_answer_to_ver_leaves_no_task_behind(
    probe: Callable[..., Result],
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
) -> None:
    _seed(seed_db, **_FORK)
    probe(_daemon(), "--no-record")
    before = invoke(runner, ["next", "--json"], env).stdout
    probe(_daemon())
    after = invoke(runner, ["next", "--json"], env).stdout

    assert "dm record deadbe01" in before
    assert "dm record deadbe01" not in after


@pytest.mark.parametrize("name", ["=1+1", "@SUM(A1)", "\N{MOUNTAIN} top"])
def test_odd_names_are_kept_as_text(
    probe: Callable[..., Result], seed_db: Callable[..., Path], name: str
) -> None:
    path = _seed(seed_db)
    probe(_daemon(node_info=_user(long_name=name)))
    assert _row(path).long_name == name


@pytest.mark.parametrize("name", ["a" * 25, "red\x1b[31m", "two\nlines"])
def test_an_invalid_name_is_left_out_and_the_rest_written(
    probe: Callable[..., Result], seed_db: Callable[..., Path], name: str
) -> None:
    path = _seed(seed_db, role="ROUTER")

    result = probe(_daemon(node_info=_user(long_name=name)))

    assert (_row(path).long_name, _row(path).role) == ("Hilltop", "CLIENT")
    assert "no valid value" in result.stderr
    assert "\x1b[31m" not in result.stderr


def test_a_rounded_position_is_left_out_with_the_reason(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, gps_lat=50.1234567, gps_lon=20.1234567)
    before = db_fingerprint(path)
    mask = 0xFFFFFFFF << 17
    rounded = mesh_pb2.Position(
        latitude_i=(501234567 & mask) + (1 << 16),
        longitude_i=(201234567 & mask) + (1 << 16),
        precision_bits=15,
    )
    for options in ((), ("--json",)):
        result = probe(_daemon(position=lambda r: [_answer(r, rounded)]), *options)
        assert result.exit_code == ExitCode.OK
        assert "the node rounds its position, and the more exact one" in result.stderr
    reasons = {(o["column"], o["reason"]) for o in _document(result)["left_out"]}
    assert reasons == {
        ("gps_lat", "coarser_than_recorded"),
        ("gps_lon", "coarser_than_recorded"),
    }
    assert db_fingerprint(path) == before


# --- when nothing is written -------------------------------------------------------------


def test_no_record_only_shows_them(
    probe: Callable[..., Result], env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    before = db_fingerprint(path)

    text, as_json = probe(_daemon(), "--no-record"), probe(_daemon(), "--no-record", "--json")

    assert "differs from database: long name Old hill -> Hilltop (not written)" in text.stderr
    assert "not recorded (--no-record)" in text.stderr
    document = _document(as_json)
    assert (document["recorded"], document["not_recorded"]) == ([], "turned_off")
    assert document["differs"]
    assert (db_fingerprint(path), _lines(env)) == (before, [])


def test_the_setting_for_automatic_records_does_not_stop_it(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    probe(_daemon(), MESHPROVISION_NO_AUTO_RECORD="1")
    assert _row(path).long_name == "Hilltop"


def test_answers_of_nobody_or_of_another_node_write_nothing(
    probe: Callable[..., Result], env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    before = db_fingerprint(path)

    def _of_another(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        return [_answer(request, _USER, sender=0xDEADBE02)]

    def _wrong_port(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        frame = _answer(request, _POSITION)
        frame.packet.decoded.portnum = 1
        return [frame]

    def _wrong_request(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        frame = _answer(request, _USER)
        frame.packet.decoded.request_id ^= 1
        return [frame]

    for answers in (
        _NOBODY,
        {**_NOBODY, "node_info": _of_another, "position": _wrong_port},
        {**_NOBODY, "node_info": _wrong_request},
    ):
        result = probe(_daemon(**answers), "--json")
        assert result.exit_code == ExitCode.PROVISIONING
        document = _document(result)
        assert (document["recorded"], document["not_recorded"]) == ([], None)
    assert (db_fingerprint(path), _lines(env)) == (before, [])


def test_the_first_of_two_answers_counts_also_when_it_is_late(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    held: list[mesh_pb2.FromRadio] = []
    renamed = mesh_pb2.User(long_name="Second", short_name="TWO")

    def _hold(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        held.extend((_answer(request, _USER), _answer(request, renamed)))
        return []

    daemon = _daemon(node_info=_hold, position=lambda r: [*held, _answer(r, _POSITION)])
    probe(daemon)
    assert _row(path).long_name == "Hilltop"


@pytest.mark.parametrize("options", [(), ("--json",), ("--json", "--no-record")])
def test_a_key_conflict_writes_nothing_not_even_the_position(
    probe: Callable[..., Result],
    env: dict[str, str],
    seed_db: Callable[..., Path],
    options: tuple[str, ...],
) -> None:
    path = _seed(seed_db, **_OLD)
    before = db_fingerprint(path)
    # The telemetry comes last, so names and position were answered well before.
    daemon = _daemon(telemetry=lambda r: [_answer(r, _METRICS, key=_OTHER_KEY)])

    result = probe(daemon, *options)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "KEY CONFLICT" in result.stderr
    if options:
        document = _document(result)
        assert (document["recorded"], document["not_recorded"]) == ([], "wrong_key")
    assert (db_fingerprint(path), _lines(env)) == (before, [])
    for command in next_commands(result.stderr):
        require_runnable(command)


def test_a_busy_database_loses_no_answer(
    probe: Callable[..., Result], seed_db: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.cli.recording.LOCK_SECONDS", 0.1)
    path = _seed(seed_db, **_OLD)
    with locking.exclusive_lock(path, timeout=1):
        text, as_json = probe(_daemon()), probe(_daemon(), "--json")

    assert (text.exit_code, as_json.exit_code) == (ExitCode.OK, ExitCode.OK)
    assert "battery 87 %" in text.stderr
    assert "differs from database: long name Old hill -> Hilltop (not written)" in text.stderr
    assert "not recorded (database busy)" in text.stderr
    assert _document(as_json)["not_recorded"] == "database_busy"
    assert _row(path).long_name == "Old hill"


def test_a_failed_save_loses_no_answer(
    probe: Callable[..., Result], seed_db: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _full(*_: object, **__: object) -> None:
        raise OSError(28, "No space left on device")

    path = _seed(seed_db, **_OLD)
    monkeypatch.setattr(OdsDatabase, "save", _full)

    result = probe(_daemon(), "--json")

    assert result.exit_code == ExitCode.OK
    assert _document(result)["not_recorded"] == "database_error"
    assert "No space left on device" in result.stderr
    assert _row(path).long_name == "Old hill"


@pytest.mark.parametrize("options", [(), ("--json",)])
def test_an_interrupt_while_it_is_written_loses_no_answer(
    probe: Callable[..., Result],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
    options: tuple[str, ...],
) -> None:
    def _interrupted(*_: object, **__: object) -> None:
        raise KeyboardInterrupt

    _seed(seed_db, **_OLD)
    monkeypatch.setattr(OdsDatabase, "save", _interrupted)

    result = probe(_daemon(), *options)

    assert result.exit_code == ExitCode.INTERRUPTED
    assert "the answers may not be recorded" in result.stderr
    if options:
        document = _document(result)
        assert document["not_recorded"] == "interrupted"
        assert document["answers"][0]["values"]["long_name"] == "Hilltop"
    else:
        assert "battery 87 %" in result.stderr


# --- a database that changes meanwhile ---------------------------------------------------


def _meanwhile(path: Path, change: Callable[[OdsDatabase], None]) -> FakeDaemon:
    """A probe during whose last request somebody else changes the database."""

    def _change(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        db = _db(path)
        change(db)
        nodes, keys = NodeRepository(db).all(), KeyRepository(db).all()
        ods_write.write_database(
            path, nodes=[n.to_row() for n in nodes], keys=[k.to_row() for k in keys], backup=False
        )
        return [_answer(request, _METRICS, key=_TARGET_KEY)]

    return _daemon(telemetry=_change)


def _update(db: OdsDatabase, **cells: Any) -> None:
    nodes = NodeRepository(db)
    nodes.upsert(nodes.get("deadbe01").with_updates(**cells), touch=False)


def test_a_row_archived_meanwhile_is_left_alone(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    gone = datetime.now(tz=UTC)

    result = probe(_meanwhile(path, lambda db: _update(db, archived_at=gone)), "--json")

    assert result.exit_code == ExitCode.OK
    assert _document(result)["not_recorded"] == "archived"
    assert "not recorded (the node is archived)" in result.stderr
    assert _row(path).long_name == "Old hill"


def test_an_archived_node_is_not_asked(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    _seed(seed_db, archived_at=datetime.now(tz=UTC))
    result = probe(_daemon(), "--json")
    assert result.exit_code == ExitCode.PROVISIONING
    assert [r["code"] for r in _document(result)["refusals"]] == ["archived"]


def test_a_row_deleted_meanwhile_is_not_made_again(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    daemon = _meanwhile(path, lambda db: NodeRepository(db).delete("deadbe01") and None)
    assert _document(probe(daemon, "--json"))["not_recorded"] == "not_in_database"
    assert NodeRepository(_db(path)).find("deadbe01") is None


def test_a_name_typed_meanwhile_stays_and_other_changes_are_kept(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    daemon = _meanwhile(path, lambda db: _update(db, long_name="Typed", notes="new"))

    result = probe(daemon)

    after = _row(path)
    assert (after.long_name, after.notes, after.role) == ("Typed", "new", "CLIENT")
    assert "the cell was changed while the node was asked" in result.stderr


def test_a_key_replaced_meanwhile_stops_everything(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)

    def _replace(db: OdsDatabase) -> None:
        KeyRepository(db).upsert(_own_key(_STRONG))

    result = probe(_meanwhile(path, _replace), "--json")

    assert _document(result)["not_recorded"] == "wrong_key"
    assert "the recorded key was changed while the node was asked" in result.stderr
    assert _row(path).long_name == "Old hill"


def test_a_version_typed_meanwhile_stays_and_does_not_date_the_row(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **{**_FORK, "long_name": "Old hill"})
    daemon = _meanwhile(path, lambda db: _update(db, firmware_version="2.8.0"))

    left = _document(probe(daemon, "--json"))["left_out"]

    assert [(one["column"], one["reason"]) for one in left] == [
        ("firmware_version", "changed_since")
    ]
    row = _row(path)
    assert (row.firmware_version, row.long_name) == ("2.8.0", "Hilltop")
    assert row.last_updated_ts is None


def test_a_row_updated_meanwhile_keeps_what_it_says(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **{**_FORK, "long_name": "Old hill"})
    soon = datetime.now(tz=UTC) + timedelta(minutes=2)
    daemon = _meanwhile(path, lambda db: _update(db, last_updated_ts=soon))

    left = _document(probe(daemon, "--json"))["left_out"]

    assert {one["reason"] for one in left} == {"row_is_newer"}
    assert {"firmware_version", "build_env", "long_name"} <= {one["column"] for one in left}
    assert _row(path).long_name == "Old hill"


def test_a_later_version_recorded_meanwhile_stays(
    probe: Callable[..., Result], env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_FORK)
    soon = datetime.now(tz=UTC) + timedelta(minutes=2)

    def _record(_: OdsDatabase) -> None:
        entry = Entry(
            kind=EntryKind.RECORDED,
            at=soon,
            database=database_name(path),
            node="deadbe01",
            name="Hilltop",
            column="firmware_version",
            before="",
            after=str(_FORK["firmware_version"]),
            source="reply",
            trust=Trust.DIRECT,
            observed_at=soon,
        )
        assert append_entries(Path(env["MESHPROVISION_CACHE_DIR"]), [entry])

    left = _document(probe(_meanwhile(path, _record), "--json"))["left_out"]

    assert ("firmware_version", "row_is_newer") in [(o["column"], o["reason"]) for o in left]
    assert _row(path).firmware_version == _FORK["firmware_version"]


def test_the_writer_itself_never_replaces_a_key(seed_db: Callable[..., Path]) -> None:
    db = _db(_seed(seed_db))
    keys = KeyRepository(db)
    judged = Judged(NodeRecord(node_id="deadbe01"), Trust.DIRECT, {}, first_key=_STRONG)
    _file_key(cast("Any", SimpleNamespace(keys=keys)), judged, datetime.now(tz=UTC))
    assert keys.get("deadbe01_pub").material() == _TARGET_KEY


def test_the_row_is_judged_again_under_the_lock(
    probe: Callable[..., Result], seed_db: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Between the first look, without the lock, and the write."""
    from meshprovision.cli.common import CliContext

    path = _seed(seed_db, **_OLD)
    opened = CliContext.open_database

    def _open(self: CliContext, **options: Any) -> Any:
        if options.get("for_write"):
            rows = [_row(path), _row(path, "deadbe0a")]
            rows[0] = rows[0].with_updates(archived_at=datetime.now(tz=UTC))
            keys = KeyRepository(_db(path)).all()
            ods_write.write_database(
                path,
                nodes=[r.to_row() for r in rows],
                keys=[k.to_row() for k in keys],
                backup=False,
            )
        return opened(self, **options)

    monkeypatch.setattr(CliContext, "open_database", _open)

    assert _document(probe(_daemon(), "--json"))["not_recorded"] == "archived"
    assert _row(path).long_name == "Old hill"


# --- a first key -------------------------------------------------------------------------


def _own_key(material: bytes, owner: str = "deadbe01") -> KeyRecord:
    return KeyRecord.from_material(owner, KeyType.ADMIN_PUBLIC, material, origin=KeyOrigin.CAPTURED)


def _keyless(*, listed: bytes | None = _STRONG, named: bytes = _STRONG) -> FakeDaemon:
    """A node whose key the database lacks; the gateway has one of it in its list."""
    return _daemon(
        settings=_settings(target_key=listed),
        node_info=_user(public_key=named),
        telemetry=lambda r: [_answer(r, _METRICS)],
    )


def test_a_first_key_that_the_gateway_had_too_is_filed(
    probe: Callable[..., Result], env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, has_key=False)

    result = probe(_keyless())

    filed = _key(path)
    assert filed is not None
    assert (filed.material(), filed.origin) == (_STRONG, KeyOrigin.CAPTURED)
    assert _noted(env)["key"] == ("", "deadbe01_pub", "probe", "channel")
    assert "key (empty) -> deadbe01_pub (probe " in result.stderr
    assert _row(path).authorized_admin_keys == ()


@pytest.mark.parametrize("listed", [None, b""])
def test_a_first_key_the_gateway_lacks_is_only_reported(
    probe: Callable[..., Result], seed_db: Callable[..., Path], listed: bytes | None
) -> None:
    path = _seed(seed_db, has_key=False, role="ROUTER")

    result = probe(_keyless(listed=listed), "--json")

    [left] = _document(result)["left_out"]
    assert (left["column"], left["reason"]) == ("key", "key_not_confirmed")
    assert left["answered"].startswith("sha256:")
    assert "first key seen, but the gateway did not have the same key" in result.stderr
    assert "`mesh adopt`" in result.stderr
    assert _key(path) is None
    assert _row(path).role == "CLIENT"  # the other answers are as good as with a recorded key


def test_a_gateway_with_another_key_than_the_node_names_stops_everything(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, has_key=False, role="ROUTER")
    before = db_fingerprint(path)

    result = probe(_keyless(listed=_STRONGER), "--json")

    assert _document(result)["not_recorded"] == "wrong_key"
    assert "names another one than the gateway has" in result.stderr
    assert db_fingerprint(path) == before


@pytest.mark.parametrize(
    ("cells", "keys", "reason"),
    [
        ({}, [_own_key(_STRONG, "deadbe02")], "key_in_use"),
        (
            {},
            [
                KeyRecord.from_material(
                    "deadbe01", KeyType.ADMIN_PRIVATE, _STRONGER, origin=KeyOrigin.CAPTURED
                )
            ],
            "key_in_use",
        ),
        ({"authorized_admin_keys": ("deadbe01_pub",)}, [], "key_of_admin"),
        (
            {"unregistered_admin_keys": (SecretStr(base64.b64encode(_STRONG).decode("ascii")),)},
            [],
            "key_of_admin",
        ),
    ],
)
def test_a_first_key_that_would_mean_more_is_not_filed(
    probe: Callable[..., Result],
    seed_db: Callable[..., Path],
    cells: dict[str, Any],
    keys: list[KeyRecord],
    reason: str,
) -> None:
    gateway = NodeRecord(node_id="deadbe0a", management=ManagementMode.TEMPLATE, **cells)
    path = seed_db(
        nodes=[NodeRecord(node_id="deadbe01"), gateway],
        keys=[_own_key(_GATEWAY_KEY, "deadbe0a"), *keys],
    )

    left = _document(probe(_keyless(), "--json"))["left_out"]

    assert [(one["column"], one["reason"]) for one in left] == [("key", reason)]
    assert _key(path) is None


def test_a_node_the_template_names_as_an_admin_gets_no_key_this_way(
    probe: Callable[..., Result],
    seed_db: Callable[..., Path],
    write_template: Callable[..., Path],
) -> None:
    write_template(admin_nodes=["DEADBE01"])
    path = _seed(seed_db, has_key=False)
    left = _document(probe(_keyless(), "--json"))["left_out"]
    assert [one["reason"] for one in left] == ["key_of_admin"]
    assert _key(path) is None


def test_a_recorded_key_is_never_touched(
    probe: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = _seed(seed_db, **_OLD)
    before = _key(path)
    probe(_daemon(node_info=_user(public_key=b""), position=_silent))
    assert _key(path) == before

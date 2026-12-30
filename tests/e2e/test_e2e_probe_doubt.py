"""Key conflicts of ``mesh probe`` without a recorded key, and odd, old and cut-off answers."""

from __future__ import annotations

import json
import signal
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from meshtastic.protobuf import mesh_pb2

from meshprovision.cli.probe_record import owners_by_key
from meshprovision.db import locking
from meshprovision.db.nodes import NodeRecord
from meshprovision.errors import ExitCode
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.test_e2e_dm_transmit import _GATEWAY_KEY
from tests.e2e.test_e2e_probe import (
    _answer,
    _daemon,
    _document,
    _seed,
    _short_waits,  # noqa: F401  # applies here too
)
from tests.e2e.test_e2e_probe_record import (
    _OLD,
    _STRONG,
    _STRONGER,
    _keyless,
    _lines,
    _meanwhile,
    _own_key,
    _row,
    _user,
    probe,  # noqa: F401  # a fixture
)
from tests.hint_lines import next_commands, require_runnable

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_BARE: dict[str, Any] = {"has_key": False, "role": "ROUTER", "long_name": "Old hill"}
_ONCE = "at most once in 12 hours"


@pytest.mark.parametrize("options", [(), ("--json",), ("--no-record",), ("--json", "--no-record")])
@pytest.mark.parametrize(
    ("listed", "named", "reason", "owner"),
    [
        (_STRONGER, _STRONG, "gateway_disagrees", None),
        (b"", _GATEWAY_KEY, "key_of_another_node", "deadbe0a"),
        (_GATEWAY_KEY, _GATEWAY_KEY, "key_of_another_node", "deadbe0a"),
    ],
)
def test_a_key_that_contradicts_is_an_alert_and_writes_nothing(
    probe: Callable[..., Result],  # noqa: F811
    env: dict[str, str],
    seed_db: Callable[..., Path],
    options: tuple[str, ...],
    listed: bytes,
    named: bytes,
    reason: str,
    owner: str | None,
) -> None:
    path = _seed(seed_db, **_BARE)
    before = db_fingerprint(path)

    result = probe(_keyless(listed=listed, named=named), *options)

    assert result.exit_code == ExitCode.PROVISIONING
    assert result.stderr.count("KEY CONFLICT") == 1
    assert (db_fingerprint(path), _lines(env)) == (before, [])
    commands = next_commands(result.stderr)
    assert commands == ([] if "--json" in options else ["mesh adopt"])
    for command in commands:
        require_runnable(command)
    if "--json" in options:
        document = _document(result)
        conflict = document["key_conflict"]
        assert (conflict["reason"], conflict["key_of_node"]) == (reason, owner)
        assert conflict["answered_key_digest"].startswith("sha256:")
        assert (conflict["gateway_key_digest"] is None) is (not listed)
        assert (document["not_recorded"], document["differs"]) == ("wrong_key", [])


def test_a_gateway_without_a_key_is_no_conflict(
    probe: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    _seed(seed_db, **_BARE)
    result = probe(_keyless(listed=b""), "--json")
    assert result.exit_code == ExitCode.OK
    assert _document(result)["key_conflict"] is None


def test_a_key_under_a_label_only_is_nobodys(
    probe: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    path = seed_db(
        nodes=[NodeRecord(node_id="deadbe01"), NodeRecord(node_id="deadbe0a")],
        keys=[_own_key(_GATEWAY_KEY, "deadbe0a"), _own_key(_STRONG, "yard")],
    )
    result = probe(_keyless(), "--json")
    assert result.exit_code == ExitCode.OK
    assert [one["reason"] for one in _document(result)["left_out"]] == ["key_in_use"]
    assert _row(path).long_name == "Hilltop"


def test_another_nodes_key_that_is_filed_meanwhile_is_seen_too(
    probe: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    from meshprovision.db.keys import KeyRepository
    from meshprovision.db.nodes import NodeRepository
    from meshprovision.db.ods import OdsDatabase

    def _file(db: OdsDatabase) -> None:
        NodeRepository(db).upsert(NodeRecord(node_id="deadbe02"))
        KeyRepository(db).upsert(_own_key(_STRONG, "deadbe02"))

    path = _seed(seed_db, **_BARE)
    daemon = _meanwhile(path, _file, proven=False, node_info=_user(public_key=_STRONG))

    result = probe(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _document(result)["key_conflict"]["key_of_node"] == "deadbe02"
    assert _row(path).long_name == "Old hill"


def test_a_name_the_sheet_cannot_hold_is_not_recorded_again_and_again(
    probe: Callable[..., Result],  # noqa: F811
    env: dict[str, str],
    seed_db: Callable[..., Path],
) -> None:
    path = _seed(seed_db)
    for options in ((), ("--force-node-info",)):
        result = probe(_daemon(node_info=_user(long_name="A\uffffB")), *options, "--json")
        [left] = _document(result)["left_out"]
        assert (left["column"], left["reason"]) == ("long_name", "not_valid")
    assert _row(path).long_name == "Hilltop"
    assert _lines(env) == []


def _placed(**fields: Any) -> Callable[[mesh_pb2.MeshPacket], list[mesh_pb2.FromRadio]]:
    place = {"latitude_i": 501234567, "longitude_i": 201234567, "precision_bits": 32}
    position = mesh_pb2.Position(**{**place, **fields})
    return lambda request: [_answer(request, position)]


def test_an_old_position_says_from_when_it_is(
    probe: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    _seed(seed_db, gps_lat=None, gps_lon=None)
    old = probe(_daemon(position=_placed(time=1_000_000_000)))
    now = int(datetime.now(tz=UTC).timestamp())
    fresh = probe(_daemon(position=_placed(time=now - 60)))

    assert "position: 50.12346, 20.12346, from 2001-09-" in old.stderr
    assert "by the node's clock" in old.stderr
    assert "by the node's clock" not in fresh.stderr


def test_an_old_position_does_not_replace_one_of_a_later_row(
    probe: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
) -> None:
    updated = datetime.now(tz=UTC) - timedelta(days=1)
    path = _seed(seed_db, gps_lat=10.5, gps_lon=10.5, last_updated_ts=updated)
    result = probe(_daemon(position=_placed(time=1_000_000_000)))
    assert "the row was updated later than that was so" in result.stderr
    assert _row(path).gps_lat == 10.5


def test_a_rounded_position_is_kept_as_it_came_and_says_how_exact_it_is(
    probe: Callable[..., Result],  # noqa: F811
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
) -> None:
    path = _seed(seed_db, gps_lat=None, gps_lon=None)
    mask = 0xFFFFFFFF << 17
    latitude, longitude = ((n & mask) + (1 << 16) for n in (501234567, 201234567))
    rounded = _placed(latitude_i=latitude, longitude_i=longitude, precision_bits=15)

    first = probe(_daemon(position=rounded))
    learned = invoke(runner, ["db", "learned"], env)
    again = probe(_daemon(position=rounded))

    for shown in (first, learned):
        assert f"latitude (empty) -> {latitude / 1e7:.7f}, within about 700 m (probe" in (
            shown.stderr
        )
    assert _row(path).gps_lat == pytest.approx(latitude / 1e7, abs=1e-9)
    assert "Nothing it answered differs from the database." in again.stderr


# --- answers that are not written, and do not come again ---------------------------------


_FORCE = "--force-node-info"


def test_answers_that_were_not_written_say_that_names_come_once(
    probe: Callable[..., Result],  # noqa: F811
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("meshprovision.cli.recording.LOCK_SECONDS", 0.1)
    path = _seed(seed_db, **_OLD)
    assert _ONCE in probe(_daemon(), "--no-record").stderr
    with locking.exclusive_lock(path, timeout=1):
        assert _ONCE in probe(_daemon(), _FORCE).stderr

    assert _ONCE not in probe(_daemon(), _FORCE).stderr  # written now
    assert _ONCE not in probe(_daemon(), _FORCE, "--no-record").stderr  # and nothing differs


@pytest.mark.parametrize("options", [(), ("--json",)])
def test_an_interrupt_shows_the_answers_that_had_come(
    probe: Callable[..., Result],  # noqa: F811
    env: dict[str, str],
    seed_db: Callable[..., Path],
    options: tuple[str, ...],
) -> None:
    def _interrupt(_: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGTERM)
        return []

    path = _seed(seed_db, **_OLD)
    before = db_fingerprint(path)

    result = probe(_daemon(position=_interrupt), *options)

    assert result.exit_code == ExitCode.INTERRUPTED
    assert "not recorded (interrupted)" in result.stderr
    assert _ONCE in result.stderr
    assert (db_fingerprint(path), _lines(env)) == (before, [])
    if options:
        document = json.loads(result.stdout)
        assert document["answers"][0]["values"]["long_name"] == "Hilltop"
        assert document["answers"][-1]["reason"] == "mesh was interrupted"
        assert (document["recorded"], document["not_recorded"]) == ([], "interrupted")
    else:
        assert "node info: short name HILL, long name Hilltop" in result.stderr
        assert "telemetry was not asked for: mesh was interrupted." in result.stderr


def test_a_nodes_own_key_is_not_another_nodes() -> None:
    rows = [NodeRecord(node_id="deadbe01"), NodeRecord(node_id="deadbe02")]
    keys = {"deadbe01_pub": _STRONG, "deadbe02_pub": _STRONGER, "yard_pub": _GATEWAY_KEY}
    assert owners_by_key(rows, keys, rows[0].node) == {_STRONGER: rows[1].node}

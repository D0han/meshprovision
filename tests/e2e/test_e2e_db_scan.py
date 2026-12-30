"""``mesh db scan``: the real library over a socket pair, against a daemon with a node list.

Every method of the library that leads to a mesh packet raises in all of these tests.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final, NoReturn

import pytest
from meshtastic.mesh_interface import MeshInterface
from meshtastic.node import Node
from meshtastic.protobuf import config_pb2, mesh_pb2, telemetry_pb2

from meshprovision.cli import recording
from meshprovision.db import locking, ods
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.errors import ExitCode
from meshprovision.learn.agreed import AGREED_FILENAME
from meshprovision.learn.journal import JOURNAL_FILENAME
from meshprovision.learn.looked import LOOKED_FILENAME
from meshprovision.nodeid import key_derived_id
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon
from tests.hint_lines import next_block, next_commands, require_runnable
from tests.library_sends import mesh_senders

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_GATEWAY: Final = 0xDEADBE0A
_HILL: Final = 0xDEADBE01
_MILL: Final = 0xDEADBE02
_STRANGER: Final = 0xDEADBE99
_KEY: Final = bytes(range(1, 33))
_MILL_KEY: Final = bytes(range(2, 34))
_GATEWAY_KEY: Final = bytes(range(3, 35))
_OTHER_KEY: Final = bytes(range(100, 132))
_OLD: Final = "2.8.3.2611010000"
_NEW: Final = "2.8.4.2612281054"
_RAK: Final = mesh_pb2.HardwareModel.RAK4631
_HELTEC: Final = mesh_pb2.HardwareModel.HELTEC_V3
_ROUTER: Final = config_pb2.Config.DeviceConfig.Role.ROUTER
_CLIENT: Final = config_pb2.Config.DeviceConfig.Role.CLIENT


@pytest.fixture(autouse=True)
def send_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make whatever leads to a mesh packet raise, and record the call."""
    calls: list[str] = []

    def _refuse(name: str) -> Callable[..., NoReturn]:
        def _raise(*_: object, **__: object) -> NoReturn:
            calls.append(name)
            raise AssertionError(f"{name} was called")

        return _raise

    for cls in (MeshInterface, Node):
        for name in mesh_senders() & set(vars(cls)):
            monkeypatch.setattr(cls, name, _refuse(name))
    return calls


def _listed(
    num: int = _HILL,
    *,
    ago: int | None = 3600,
    key: bytes = _KEY,
    names: tuple[str, str] = ("Hill", "Hilltop"),
    model: int = _RAK,
    role: int = _ROUTER,
    has_user: bool = True,
) -> mesh_pb2.FromRadio:
    """Build one record of the node list, as the device sends it."""
    info = mesh_pb2.NodeInfo(num=num, snr=5.5, hops_away=1)
    if ago is not None:
        info.last_heard = int(time.time()) - ago
    if has_user:
        info.user.CopyFrom(
            mesh_pb2.User(
                id=f"!{num:08x}",
                short_name=names[0],
                long_name=names[1],
                hw_model=model,  # type: ignore[arg-type]
                role=role,  # type: ignore[arg-type]
                public_key=key,
            )
        )
    info.device_metrics.CopyFrom(telemetry_pb2.DeviceMetrics(battery_level=80))
    return mesh_pb2.FromRadio(node_info=info)


def _itself(version: str = _NEW, key: bytes = _GATEWAY_KEY) -> tuple[mesh_pb2.FromRadio, ...]:
    """Build what the device says of itself."""
    metadata = mesh_pb2.DeviceMetadata(firmware_version=version, hw_model=_RAK)
    own = _listed(_GATEWAY, ago=None, key=key, names=("Base", "Base station"), role=_CLIENT)
    return own, mesh_pb2.FromRadio(metadata=metadata)


def _row(node: str, long_name: str, **changes: Any) -> NodeRecord:
    row = {
        "node_id": node,
        "short_name": long_name[:4],
        "long_name": long_name,
        "firmware_version": _OLD,
        "role": "ROUTER",
        "management": ManagementMode.TEMPLATE,
        "last_updated_ts": datetime.now(tz=UTC) - timedelta(days=3),
        "notes": "kept",
    }
    return NodeRecord(**{**row, **changes})


def _key(node: str, key: bytes) -> KeyRecord:
    return KeyRecord(
        key_ref=ref_for(node, KeyType.ADMIN_PUBLIC),
        owner_node_id=node,
        key_type=KeyType.ADMIN_PUBLIC,
        key_value=base64.b64encode(key).decode("ascii"),
    )


@pytest.fixture
def seed(seed_db: Callable[..., Path]) -> Callable[..., Path]:
    """Write Hilltop, Old mill and the base station; keyword arguments change Hilltop's row."""

    def _seed(*, keys: Sequence[KeyRecord] | None = None, **changes: Any) -> Path:
        rows = [
            _row("deadbe01", "Hilltop", **changes),
            _row("deadbe02", "Old mill"),
            _row("deadbe0a", "Base station", short_name="Base", role="CLIENT"),
        ]
        usual = [
            _key("deadbe01", _KEY),
            _key("deadbe02", _MILL_KEY),
            _key("deadbe0a", _GATEWAY_KEY),
        ]
        return seed_db(nodes=rows, keys=usual if keys is None else keys)

    return _seed


@pytest.fixture
def scan(
    runner: CliRunner, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, send_calls: list[str]
) -> Callable[..., Result]:
    def _run(
        *records: mesh_pb2.FromRadio,
        options: Sequence[str] = (),
        before: Sequence[str] = (),
        itself: Sequence[mesh_pb2.FromRadio] | None = None,
        more: dict[str, str] | None = None,
    ) -> Result:
        own = _itself(_OLD) if itself is None else itself
        daemon = FakeDaemon(settings=lambda: [*own, *records]).install(monkeypatch)
        argv = [*before, "db", "scan", "--host", "192.0.2.1", *options]
        result = invoke(runner, argv, {**env, **(more or {})})
        assert send_calls == []
        assert set(daemon.sent()) <= {"want_config_id", "heartbeat", "disconnect"}
        # A heartbeat with nonce 1 makes the firmware broadcast its node info.
        assert {message.heartbeat.nonce for message in daemon.received} <= {0}
        return result

    return _run


def _cells(path: Path, node: str = "deadbe01") -> dict[str, Any]:
    [row] = [row for row in ods.load_database(path).nodes if row["node_id"] == node]
    return dict(row)


def _recorded(result: Result) -> list[str]:
    return [
        line.split(" (")[0]
        for line in result.stderr.splitlines()
        if line.startswith(("recorded:", "would record:"))
    ]


def _cache_files(env: dict[str, str]) -> list[str]:
    root = Path(env["MESHPROVISION_CACHE_DIR"])
    return sorted(str(path.relative_to(root)) for path in root.rglob("*") if path.is_file())


def test_a_missing_model_and_what_the_device_runs_are_recorded(
    scan: Callable[..., Result], seed: Callable[..., Path], env: dict[str, str]
) -> None:
    path = seed()
    updated = _cells(path)["last_updated_ts"]

    result = scan(_listed(), itself=_itself())

    assert result.exit_code == ExitCode.OK, result.stderr
    assert result.stdout == ""
    assert _recorded(result) == [
        f"recorded: Base station firmware {_OLD} -> {_NEW}",
        "recorded: Base station hardware",
        "recorded: Hilltop hardware",
    ]
    assert "RAK4631 (gateway deadbe0a " in result.stderr
    row = _cells(path)
    assert (row["hw_model"], row["firmware_version"], row["notes"]) == ("RAK4631", _OLD, "kept")
    assert row["last_updated_ts"] == updated
    assert _cells(path, "deadbe0a")["firmware_version"] == _NEW
    assert next_commands(result.stderr) == ["mesh db learned"]


def test_the_table_says_what_the_device_knows(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    seed(hw_model="RAK4631")

    result = scan(_listed(role=_CLIENT, names=("Hill", "Hill top")), _listed(_STRANGER, key=b""))

    assert "deadbe0a has 3 node(s) in its list, itself included; 2 of them in the" in result.stderr
    [line] = [text for text in result.stderr.splitlines() if text.strip().startswith("deadbe01")]
    said = "deadbe01 Hilltop 1 h ago 1 5.5 same long name Hill top, role CLIENT"
    assert line.split() == said.split()
    assert "Not in its list: deadbe02." in result.stderr
    assert "A node list has no firmware versions" in result.stderr
    assert "deadbe99" not in result.stderr
    assert next_commands(result.stderr) == ["mesh db learned --differs"]


def test_names_and_role_are_noted_and_never_written(
    scan: Callable[..., Result],
    seed: Callable[..., Path],
    runner: CliRunner,
    env: dict[str, str],
) -> None:
    path = seed(hw_model="HELTEC_V3")

    document = json.loads(scan(_listed(role=_CLIENT, names=("X", "Y")), options=["--json"]).stdout)

    assert {(entry["column"], entry["reason"]) for entry in document["differs"]} == {
        ("short_name", None),
        ("long_name", None),
        ("role", None),
        ("hw_model", "model_is_recorded"),
    }
    row = _cells(path)
    assert (row["long_name"], row["role"], row["hw_model"]) == ("Hilltop", "ROUTER", "HELTEC_V3")
    shown = invoke(runner, ["db", "learned", "--differs"], env).stderr
    assert "role: the database has ROUTER, but CLIENT was seen (gateway deadbe0a " in shown
    assert "only heard the node never replaces a recorded model" in shown

    scan(_listed(model=_HELTEC))  # now it agrees

    assert "No difference is noted" in invoke(runner, ["db", "learned", "--differs"], env).stderr


def test_the_document_has_every_part(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    seed()

    result = scan(_listed(), _listed(_STRANGER, key=_MILL_KEY), options=["--json"])
    document = json.loads(result.stdout)

    assert list(document) == [
        "generated_at",
        "gateway_id",
        "dry_run",
        "listed",
        "nodes",
        "not_listed",
        "keys_elsewhere",
        "would_record",
        "recorded",
        "not_recorded",
        "differs",
    ]
    assert (document["gateway_id"], document["listed"]) == ("deadbe0a", 3)
    own, hill = document["nodes"]
    assert (own["is_gateway"], own["heard_at"], own["key"]) == (True, None, "same")
    assert (hill["node_id"], hill["name"], hill["hops"]) == ("deadbe01", "Hilltop", 1)
    assert (hill["snr"], hill["battery_percent"], hill["key"]) == (5.5, 80, "same")
    assert document["not_listed"] == ["deadbe02"]
    assert document["keys_elsewhere"] == [
        {"node_id": "deadbe99", "key_of": "deadbe02", "is_derived_id": False}
    ]
    assert {entry["source"] for entry in document["recorded"]} == {"device", "gateway deadbe0a"}
    assert next_block(result.stderr) == ""


def test_with_another_key_nothing_else_counts(
    scan: Callable[..., Result],
    seed: Callable[..., Path],
    runner: CliRunner,
    env: dict[str, str],
) -> None:
    path = seed()

    result = scan(_listed(key=_OTHER_KEY, names=("X", "Evil"), role=_CLIENT))

    assert _cells(path)["hw_model"] == ""
    assert "Hilltop (deadbe01) is listed with a key that is not its database key" in result.stderr
    assert "run `mesh adopt`" in result.stderr
    assert "Evil" not in result.stderr
    assert next_commands(result.stderr) == ["mesh network keys", "mesh db learned --differs"]
    shown = invoke(runner, ["db", "learned", "--differs"], env).stderr
    assert "key: it was heard with another key than the recorded one (gateway" in shown
    for text in (result.stderr, shown, (path.parent / "x").name, _journal(env)):
        assert base64.b64encode(_OTHER_KEY).decode() not in text
        assert _OTHER_KEY.hex() not in text


def _journal(env: dict[str, str]) -> str:
    return (Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME).read_text(encoding="utf-8")


@pytest.mark.parametrize("changes", [{"key": _OTHER_KEY}, {"names": ("X", "Y"), "role": _CLIENT}])
def test_a_record_from_the_future_is_shown_and_not_noted(
    changes: dict[str, Any],
    scan: Callable[..., Result],
    seed: Callable[..., Path],
    runner: CliRunner,
    env: dict[str, str],
) -> None:
    path = seed()

    result = scan(_listed(ago=-30 * 86400, **changes))

    assert "in the future" in result.stderr
    assert ("not its database key" in result.stderr) is ("key" in changes)
    assert _cells(path)["hw_model"] == ""
    assert "deadbe01" not in _journal(env)
    assert "No difference is noted" in invoke(runner, ["db", "learned", "--differs"], env).stderr


def test_another_key_of_the_connected_device_is_said_as_such(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()

    result = scan(itself=_itself(key=_OTHER_KEY))

    [line] = [text for text in result.stderr.splitlines() if text.startswith("warning: Base")]
    assert "(deadbe0a) is the connected device and has a key that is not its database key" in line
    assert "If it is yours, run `mesh adopt` on it." in line
    assert "connect to the node" not in line
    assert "old key" not in line
    assert _cells(path, "deadbe0a")["firmware_version"] == _OLD


def test_a_connected_device_that_uses_a_key_derived_id_is_another_device(
    scan: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    node = key_derived_id(_KEY)
    seed_db(nodes=[_row(node.hex, "Hilltop")], keys=[_key(node.hex, _KEY)])
    mine = mesh_pb2.FromRadio(my_info=mesh_pb2.MyNodeInfo(my_node_num=int(node)))

    result = scan(itself=[mine, _listed(int(node), key=_OTHER_KEY)])

    assert "is the connected device and has a key that is not" in result.stderr
    assert "so this is another device using its id" in result.stderr


def test_the_device_is_not_closed_before_the_library_has_said_hello(
    scan: Callable[..., Result],
    seed: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The library sends its first heartbeat after it said that it is connected."""
    seed()
    send = MeshInterface.sendHeartbeat

    def _slow(self: MeshInterface) -> None:
        threading.Event().wait(0.2)  # time.sleep does nothing in the tests
        send(self)

    monkeypatch.setattr(MeshInterface, "sendHeartbeat", _slow)

    result = scan(_listed())

    assert result.exit_code == ExitCode.OK
    assert "Traceback" not in result.stderr + caplog.text
    assert "Socket send error" not in result.stderr + caplog.text


def test_many_scans_in_a_row_print_no_traceback(
    scan: Callable[..., Result], seed: Callable[..., Path], caplog: pytest.LogCaptureFixture
) -> None:
    seed()

    said = "".join(scan(_listed()).stderr for _ in range(40)) + caplog.text

    assert "Traceback" not in said
    assert "Socket send error" not in said


def test_a_key_difference_ends_when_the_node_was_read_since(
    scan: Callable[..., Result],
    seed: Callable[..., Path],
    runner: CliRunner,
    env: dict[str, str],
) -> None:
    seed()
    scan(_listed(key=_OTHER_KEY))
    seed(last_updated_ts=datetime.now(tz=UTC))

    assert "No difference is noted" in invoke(runner, ["db", "learned", "--differs"], env).stderr


def test_a_key_difference_ends_when_the_recorded_key_is_heard_again(
    scan: Callable[..., Result],
    seed: Callable[..., Path],
    runner: CliRunner,
    env: dict[str, str],
) -> None:
    seed(hw_model="RAK4631")
    scan(_listed(key=_OTHER_KEY))
    assert "key: it was" in invoke(runner, ["db", "learned", "--differs"], env).stderr

    scan(_listed(ago=60))

    last = json.loads(_journal(env).splitlines()[-1])
    assert (last["kind"], last["column"], last["before"]) == ("agrees", "key", "deadbe01_pub")
    assert "No difference is noted" in invoke(runner, ["db", "learned", "--differs"], env).stderr


def test_another_key_on_a_key_derived_id_is_another_device(
    scan: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    node = key_derived_id(_KEY)
    seed_db(nodes=[_row(node.hex, "Hilltop")], keys=[_key(node.hex, _KEY)])

    result = scan(_listed(int(node), key=_OTHER_KEY))

    assert "so this is another device using its id" in result.stderr


@pytest.mark.parametrize(
    ("node", "said"),
    [
        (_STRANGER, "!deadbe99: a clone, or a device restored from the same backup"),
        (int(key_derived_id(_KEY)), "run `mesh db renumber deadbe01`; otherwise it is a clone"),
    ],
)
def test_our_key_under_another_id_is_an_alert(
    node: int, said: str, scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    seed(hw_model="RAK4631")

    result = scan(_listed(node))

    assert "Hilltop (deadbe01)'s database key is listed for" in result.stderr
    assert said in result.stderr


def test_a_record_without_our_nodes_key_fills_nothing(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()

    result = scan(_listed(key=b""))

    assert _cells(path)["hw_model"] == ""
    assert "not heard" in result.stderr


def test_without_a_recorded_key_the_model_is_filled(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed(keys=[])

    scan(_listed())

    assert _cells(path)["hw_model"] == "RAK4631"


@pytest.mark.parametrize("ago", [None, 4 * 86400, -7200])
def test_a_record_of_no_or_a_wrong_time_fills_nothing(
    ago: int | None, scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()

    result = scan(_listed(ago=ago))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _cells(path)["hw_model"] == ""


@pytest.mark.parametrize("how", ["--dry-run", "--no-record", "env"])
def test_nothing_at_all_is_written_when_it_is_only_to_look(
    how: str, scan: Callable[..., Result], seed: Callable[..., Path], env: dict[str, str]
) -> None:
    path = seed()
    before, files = db_fingerprint(path), _cache_files(env)
    is_env = how == "env"

    result = scan(
        _listed(role=_CLIENT),
        options=[] if is_env else [how],
        more={"MESHPROVISION_NO_AUTO_RECORD": "1"} if is_env else None,
    )

    assert db_fingerprint(path) == before
    assert _cache_files(env) == files
    assert "would record: Hilltop hardware (empty) -> RAK4631" in result.stderr
    assert "role CLIENT" in result.stderr
    again = ["mesh db scan --host 192.0.2.1"] if how == "--dry-run" else []
    assert next_commands(result.stderr) == again


def test_the_document_of_a_dry_run_says_what_would_be_written(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    seed()

    dry = json.loads(scan(_listed(), options=["--dry-run", "--json"]).stdout)
    off = json.loads(scan(_listed(), options=["--no-record", "--json"]).stdout)

    assert (dry["dry_run"], dry["recorded"], dry["not_recorded"]) == (True, [], None)
    assert {entry["node_id"] for entry in dry["would_record"]} == {"deadbe01", "deadbe0a"}
    assert (off["dry_run"], off["recorded"], off["not_recorded"]) == (False, [], "turned_off")
    assert off["would_record"] == [
        {**entry, "observed_at": new["observed_at"]}
        for entry, new in zip(dry["would_record"], off["would_record"], strict=True)
    ]


def test_record_overrides_the_setting(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()

    scan(_listed(), options=["--record"], more={"MESHPROVISION_NO_AUTO_RECORD": "1"})

    assert _cells(path)["hw_model"] == "RAK4631"


def test_a_busy_database_does_not_fail_the_command(
    scan: Callable[..., Result], seed: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed()
    monkeypatch.setattr(recording, "LOCK_SECONDS", 0.1)

    with locking.exclusive_lock(path):
        result = scan(_listed())

    assert result.exit_code == ExitCode.OK
    assert "not recorded (database busy)" in result.stderr
    assert _cells(path)["hw_model"] == ""


def test_a_file_open_in_libreoffice_is_left_alone(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()
    (path.parent / f".~lock.{path.name}#").write_text("somebody", encoding="utf-8")

    result = scan(_listed())

    assert "not recorded (open in LibreOffice)" in result.stderr
    assert _cells(path)["hw_model"] == ""


def test_a_cell_that_was_emptied_stays_empty(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    seed()
    scan(_listed())
    path = seed()

    scan(_listed(ago=60))

    assert _cells(path)["hw_model"] == ""


def test_a_second_scan_changes_nothing(
    scan: Callable[..., Result], seed: Callable[..., Path], env: dict[str, str]
) -> None:
    path = seed()
    scan(_listed(role=_CLIENT))
    before, journal = db_fingerprint(path), _journal(env)

    result = scan(_listed(role=_CLIENT, ago=60))

    assert _recorded(result) == []
    assert (db_fingerprint(path), _journal(env)) == (before, journal)


def test_an_archived_node_is_not_compared(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed(archived_at=datetime.now(tz=UTC))

    result = scan(_listed(), _listed(_STRANGER, key=_KEY))

    assert "Hilltop" not in result.stderr
    assert _cells(path)["hw_model"] == ""


def test_hostile_records_change_and_print_nothing_odd(
    scan: Callable[..., Result], seed: Callable[..., Path], env: dict[str, str]
) -> None:
    path = seed()
    records = [
        _listed(names=("=1+1", '=HYPERLINK("http://x")\x1b[2J\n' + "A" * 300), model=9999),
        _listed(0, key=_KEY),
        _listed(_GATEWAY, key=_OTHER_KEY, names=("Fake", "Fake")),
        _listed(_MILL, has_user=False),
        *(_listed(0x10000000 + n, key=b"", ago=None) for n in range(3000)),
    ]

    result = scan(*records, itself=_itself("=cmd()", key=_GATEWAY_KEY))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "\x1b" not in result.stderr
    assert "A" * 65 not in "".join(result.stderr.split())
    assert _recorded(result) == []
    assert _cells(path)["long_name"] == "Hilltop"
    assert _cells(path, "deadbe0a")["firmware_version"] == _OLD
    # Of two records about one node the later counts, as in the library itself.
    assert "Base station (deadbe0a) is the connected device and has a key that" in result.stderr
    assert "A" * 65 not in _journal(env)


def test_names_the_library_made_up_are_no_difference(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    seed()

    result = scan(_listed(has_user=False), options=["--json"])

    assert json.loads(result.stdout)["differs"] == []


def test_a_device_the_database_does_not_know_still_tells_of_the_others(
    scan: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    path = seed_db(nodes=[_row("deadbe01", "Hilltop")], keys=[_key("deadbe01", _KEY)])

    result = scan(_listed())

    assert "1 of them in the database" in result.stderr
    assert _cells(path)["hw_model"] == "RAK4631"


def test_an_empty_database_is_told_so(
    scan: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[])

    result = scan(_listed())

    assert result.exit_code == ExitCode.OK
    assert "0 of them in the database." in result.stderr
    assert "Heard differently" not in result.stderr


def test_a_database_that_does_not_load_ends_it_before_connecting(
    runner: CliRunner, env: dict[str, str], db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path.write_bytes(b"no database")
    daemon = FakeDaemon().install(monkeypatch)

    result = invoke(runner, ["db", "scan", "--host", "192.0.2.1"], env)

    assert result.exit_code == ExitCode.DB
    assert daemon.received == []


def test_a_device_that_cannot_be_reached_is_an_error(
    runner: CliRunner, env: dict[str, str], seed: Callable[..., Path], monkeypatch: Any
) -> None:
    path = seed()
    before = db_fingerprint(path)
    FakeDaemon(connections=0).install(monkeypatch)

    result = invoke(runner, ["db", "scan", "--host", "192.0.2.1"], env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert db_fingerprint(path) == before


def test_no_hints_prints_none(scan: Callable[..., Result], seed: Callable[..., Path]) -> None:
    seed()

    assert next_block(scan(_listed(), before=["--no-hints"]).stderr) == ""


def test_every_hint_can_be_run(scan: Callable[..., Result], seed: Callable[..., Path]) -> None:
    seed()

    result = scan(_listed(role=_CLIENT), _listed(_STRANGER), options=["--dry-run"])

    commands = next_commands(result.stderr)
    assert commands == ["mesh db scan --host 192.0.2.1", "mesh network keys"]
    for line in commands:
        require_runnable(line)


def test_a_dry_run_that_would_not_record_names_no_command_that_does(
    scan: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    seed()

    assert next_block(scan(_listed(), options=["--dry-run", "--no-record"]).stderr) == ""


def test_the_devices_own_word_is_not_held_against_a_cell_later(
    scan: Callable[..., Result], seed: Callable[..., Path], env: dict[str, str]
) -> None:
    """Else a website could not write that version again after somebody changed the cell."""
    seed()

    scan()

    assert AGREED_FILENAME not in _cache_files(env)


def test_a_scan_is_remembered_for_mesh_next(
    scan: Callable[..., Result], seed: Callable[..., Path], env: dict[str, str]
) -> None:
    seed(hw_model="RAK4631")

    scan(_listed())

    assert LOOKED_FILENAME in _cache_files(env)
    assert AGREED_FILENAME in _cache_files(env)

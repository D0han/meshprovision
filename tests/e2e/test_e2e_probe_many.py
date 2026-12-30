"""``mesh probe`` of several nodes: one connection, one after the other, one budget check.

What went out is read off the fake gateway's end of the link, as in ``test_e2e_probe.py``.
"""

from __future__ import annotations

import base64
import hashlib
import signal
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest
from meshtastic.protobuf import config_pb2, mesh_pb2, portnums_pb2

from meshprovision.cli import probe_transmit
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm.airtime import write_journal
from meshprovision.errors import ConnectionFailedError, ExitCode
from meshprovision.learn.asked import read_asked
from meshprovision.remote.airtime_share import AirtimeCharge
from meshprovision.remote.probe_plan import ProbeKind
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon
from tests.e2e.test_e2e_dm_transmit import (
    _GATEWAY,
    _GATEWAY_KEY,
    _come_back_as,
    _journal,
    _packets,
    _settings,
)
from tests.e2e.test_e2e_probe import (
    _METRICS,
    _POSITION,
    _answer,
    _document,
    _error,
    _short_waits,  # noqa: F401  # applies here too
)
from tests.e2e.test_e2e_probe_record import _row
from tests.hint_lines import next_commands, require_runnable

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_Port = portnums_pb2.PortNum
_NODES: Final[tuple[str, ...]] = ("deadbe01", "deadbe02", "deadbe03")
_KEYS: Final[dict[str, bytes]] = {
    node: hashlib.sha256(node.encode()).digest() for node in (*_NODES, "deadbe04")
}
_LONG_FAST: Final[int] = config_pb2.Config.LoRaConfig.ModemPreset.LONG_FAST
_ALL_PORTS: Final[list[int]] = [_Port.NODEINFO_APP, _Port.POSITION_APP, _Port.TELEMETRY_APP]
_REACH: Final[tuple[str, ...]] = ("--gateway", "deadbe0a", "--host", "192.0.2.1")


def _user(node: str) -> mesh_pb2.User:
    name = f"New {node[-2:]}"
    return mesh_pb2.User(
        id=f"!{node}", long_name=name, short_name=node[-2:], public_key=_KEYS[node]
    )


def _hills(
    *,
    listed: dict[str, bytes] | None = None,
    preset: int | None = None,
    node_num: int = _GATEWAY,
    **scripts: Callable[[mesh_pb2.MeshPacket], list[mesh_pb2.FromRadio]],
) -> FakeDaemon:
    """A gateway with three nodes behind it. A script answers for one node, by its last digits."""
    own = {} if preset is None else {"preset": preset}

    def _build() -> Sequence[mesh_pb2.FromRadio]:
        frames = [*_settings(target_key=None, **own)()]
        base = mesh_pb2.NodeInfo(num=node_num)
        base.user.id = f"!{node_num:08x}"
        base.user.long_name, base.user.short_name = "Base station", "BASE"
        base.user.public_key = _GATEWAY_KEY
        frames.append(mesh_pb2.FromRadio(node_info=base))
        for node, key in {**_KEYS, **(listed or {})}.items():
            info = mesh_pb2.NodeInfo(num=int(node, 16))
            info.user.id, info.user.public_key = f"!{node}", key
            frames.append(mesh_pb2.FromRadio(node_info=info))
        return frames

    def _handle(packet: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        status = mesh_pb2.QueueStatus(free=15, maxlen=16, mesh_packet_id=packet.id)
        script = scripts.get(f"n{packet.to & 0xFF:02x}", _everything)
        return [mesh_pb2.FromRadio(queueStatus=status), *script(packet)]

    return FakeDaemon(node_num=node_num, settings=_build, answers=_handle)


def _everything(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
    node = f"{request.to:08x}"
    answers: dict[int, tuple[Any, bytes]] = {
        _Port.NODEINFO_APP: (_user(node), b""),
        _Port.POSITION_APP: (_POSITION, b""),
        _Port.TELEMETRY_APP: (_METRICS, _KEYS[node]),
    }
    message, key = answers[request.decoded.portnum]
    return [_answer(request, message, sender=request.to, key=key)]


def _nothing(_: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
    return []


def _asked(daemon: FakeDaemon) -> list[tuple[str, int]]:
    return [(f"{packet.to:08x}", packet.decoded.portnum) for packet in _packets(daemon)]


def _every_port(*nodes: str) -> list[tuple[str, int]]:
    return [(node, port) for node in nodes for port in _ALL_PORTS]


@pytest.fixture
def database(seed_db: Callable[..., Path]) -> Path:
    keys = {**_KEYS, "deadbe0a": _GATEWAY_KEY}
    return seed_db(
        nodes=[
            *(
                NodeRecord(node_id=node, long_name=f"Old {node[-2:]}", fleet="hills")
                for node in _NODES
            ),
            NodeRecord(node_id="deadbe04", archived_at=datetime.now(tz=UTC), fleet="hills"),
            NodeRecord(node_id="deadbe0a", management=ManagementMode.TEMPLATE, fleet="hills"),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for(node, KeyType.ADMIN_PUBLIC),
                owner_node_id=node,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(key).decode("ascii"),
            )
            for node, key in keys.items()
        ],
    )


@pytest.fixture
def pauses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Shorten the pause, and note after which node each one came."""
    found: list[str] = []
    original = probe_transmit._pause

    def _pause(packets: Any, run: Any) -> None:
        found.append(run.request.target.node.hex)
        original(packets, run)

    monkeypatch.setattr(probe_transmit, "PAUSE_SECONDS", 0.3)
    monkeypatch.setattr(probe_transmit, "_pause", _pause)
    return found


@pytest.fixture
def probe(
    runner: CliRunner,
    env: dict[str, str],
    database: Path,
    pauses: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Result]:
    def _run(daemon: FakeDaemon | None, *words: str, transmit: bool = True, **more: str) -> Result:
        if daemon is not None:
            daemon.install(monkeypatch)
        argv = ["probe", *words, *_REACH, *(["--transmit"] if transmit else [])]
        result = invoke(runner, argv, {**env, **more})
        for key in (*_KEYS.values(), _GATEWAY_KEY):
            for shown in (base64.b64encode(key).decode(), key.hex()):
                assert shown not in result.output
        return result

    return _run


def _codes(result: Result) -> dict[str, int]:
    return {one["node"]: one["exit_code"] for one in _document(result)["results"]}


# --- the dry run -------------------------------------------------------------------------


def test_a_dry_run_shows_every_node_and_the_total_and_sends_nothing(
    probe: Callable[..., Result], env: dict[str, str]
) -> None:
    result = probe(None, *_NODES, transmit=False)

    assert result.exit_code == ExitCode.OK, result.output
    for part in ("!deadbe01", "!deadbe02", "!deadbe03", "All together: 23.8", "30 s apart"):
        assert part in result.stdout
    assert _journal(env) == []
    [command] = next_commands(result.stderr)
    assert command.endswith("--transmit")
    require_runnable(command)


def test_the_document_of_a_dry_run_lists_the_plans(probe: Callable[..., Result]) -> None:
    document = _document(probe(None, *_NODES[:2], "--json", transmit=False))
    assert (document["dry_run"], document["sent"], document["verdict"]) == (True, False, "allowed")
    assert [one["node"] for one in document["results"]] == ["!deadbe01", "!deadbe02"]
    airtime = document["airtime"]
    costs = [one["estimate"]["ledger"]["relay_seconds"] for one in document["results"]]
    assert airtime["relay_seconds"] == pytest.approx(sum(costs), abs=0.01)
    assert airtime["budget_seconds"] == 36


# --- sending -----------------------------------------------------------------------------


def test_each_node_is_asked_in_turn_over_one_connection_and_recorded(
    probe: Callable[..., Result], env: dict[str, str], database: Path, pauses: list[str]
) -> None:
    daemon = _hills()

    result = probe(daemon, *_NODES)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _asked(daemon) == _every_port(*_NODES)
    assert len(daemon._threads) == 1
    assert pauses == ["deadbe01", "deadbe02"]
    assert [charge["node_id"] for charge in _journal(env)] == [*_NODES]
    assert [_row(database, node).long_name for node in _NODES] == ["New 01", "New 02", "New 03"]
    assert "change(s)" in result.stderr
    [command] = next_commands(result.stderr)
    assert command == "mesh db learned"


def test_one_node_named_twice_is_asked_once_and_reported_as_one(
    probe: Callable[..., Result],
) -> None:
    daemon = _hills()
    result = probe(daemon, "deadbe01", "!DEADBE01", "--json")
    document = _document(result)
    assert "!deadbe01 is listed twice, asked once." in result.stderr
    assert document["node"] == "!deadbe01"
    assert _asked(daemon) == _every_port("deadbe01")


def test_the_document_has_each_node_and_the_highest_exit_code_wins(
    probe: Callable[..., Result], database: Path
) -> None:
    result = probe(_hills(n02=_nothing), *_NODES, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    document = _document(result)
    assert (document["sent"], document["exit_code"]) == (True, 5)
    assert _codes(result) == {"!deadbe01": 0, "!deadbe02": 5, "!deadbe03": 0}
    assert [one["not_asked"] for one in document["results"]] == [None] * 3
    assert document["results"][0]["recorded"]
    assert [_row(database, node).long_name for node in _NODES] == ["New 01", "Old 02", "New 03"]


def test_a_silent_node_is_named_in_a_hint_that_sends_nothing(
    probe: Callable[..., Result],
) -> None:
    result = probe(_hills(n02=_nothing), *_NODES)
    commands = next_commands(result.stderr)
    assert commands[-1] == "mesh probe deadbe02 --gateway deadbe0a --host 192.0.2.1"
    for command in commands:
        require_runnable(command)


def test_an_answer_that_comes_during_the_pause_counts_for_its_node(
    probe: Callable[..., Result], monkeypatch: pytest.MonkeyPatch, database: Path
) -> None:
    late: list[mesh_pb2.MeshPacket] = []

    def _late(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        late.append(request)
        return []

    original = probe_transmit._pause

    def _pause(packets: Any, run: Any) -> None:
        if late:
            [frame] = _everything(late[0])
            late.clear()
            packets.add(frame.packet)
        original(packets, run)

    monkeypatch.setattr(probe_transmit, "_pause", _pause)

    result = probe(_hills(n01=_late), *_NODES[:2], "--no-position", "--no-telemetry", "--json")

    assert _codes(result) == {"!deadbe01": 0, "!deadbe02": 0}
    assert _row(database, "deadbe01").long_name == "New 01"


# --- what stops one node, and what stops the run -----------------------------------------


def test_a_key_conflict_leaves_out_that_node_only(
    probe: Callable[..., Result], database: Path, env: dict[str, str]
) -> None:
    def _clone(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        user = _user("deadbe01")
        user.public_key = _KEYS["deadbe04"]
        return [_answer(request, user, sender=request.to)]

    daemon = _hills(n01=_clone)

    result = probe(daemon, *_NODES[:2])

    assert result.exit_code == ExitCode.PROVISIONING
    assert _asked(daemon) == [("deadbe01", _Port.NODEINFO_APP), *_every_port("deadbe02")]
    assert "KEY CONFLICT" in result.stderr
    assert [_row(database, node).long_name for node in _NODES[:2]] == ["Old 01", "New 02"]
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    assert [entry.node for entry in read_asked(cache)] == ["deadbe02"]


def test_a_node_the_gateway_has_another_key_for_is_skipped_and_not_charged(
    probe: Callable[..., Result], env: dict[str, str]
) -> None:
    daemon = _hills(listed={"deadbe01": _KEYS["deadbe04"]})

    result = probe(daemon, *_NODES[:2], "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _asked(daemon) == _every_port("deadbe02")
    assert [charge["node_id"] for charge in _journal(env)] == ["deadbe02"]
    first = _document(result)["results"][0]
    assert first["refusals"][0]["code"] == "target_key_mismatch"
    assert first["not_asked"] == first["refusals"][0]["message"]


def test_the_wrong_gateway_ends_the_run_before_anything_is_sent(
    probe: Callable[..., Result], env: dict[str, str]
) -> None:
    daemon = _hills(node_num=0xDEADBE0B)

    result = probe(daemon, *_NODES, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []
    assert _journal(env) == []
    codes = [[f["code"] for f in one["refusals"]] for one in _document(result)["results"]]
    assert codes == [["wrong_gateway"], [], []]
    assert all(one["not_asked"] for one in _document(result)["results"])


def test_a_lost_connection_ends_the_run_and_keeps_what_came(
    probe: Callable[..., Result],
    env: dict[str, str],
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    daemon = _hills()
    drop = _come_back_as(daemon, 0xDEADBE77)
    original = probe_transmit._pause

    def _pause(*args: Any) -> None:
        original(*args)
        drop()

    monkeypatch.setattr(probe_transmit, "_pause", _pause)

    result = probe(daemon, *_NODES)

    assert result.exit_code == ExitCode.PROVISIONING
    assert _asked(daemon) == _every_port("deadbe01")
    assert len(_journal(env)) == 1
    assert _row(database, "deadbe01").long_name == "New 01"
    assert "not asked: Old 02: The connection to the gateway was lost" in result.stderr
    assert "not asked: Old 03" in result.stderr
    assert "stays charged to the journal" not in result.stderr  # the others never were


def test_a_request_the_library_could_not_hand_over_ends_the_run_with_a_warning(
    probe: Callable[..., Result], monkeypatch: pytest.MonkeyPatch, pauses: list[str]
) -> None:
    original = probe_transmit._send

    def _send(iface: Any, packet: Any, *rest: Any, **more: Any) -> float:
        if packet.kind is ProbeKind.POSITION:
            raise ConnectionFailedError("gone")
        return original(iface, packet, *rest, **more)

    monkeypatch.setattr(probe_transmit, "_send", _send)
    daemon = _hills()

    result = probe(daemon, *_NODES[:2])

    assert (_asked(daemon), pauses) == ([("deadbe01", _Port.NODEINFO_APP)], [])
    assert "The connection to the gateway was made again" in " ".join(result.stderr.split())


def test_a_connection_lost_with_one_node_is_not_waited_on_for_the_next(
    probe: Callable[..., Result], pauses: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = _hills()
    drop = _come_back_as(daemon, _GATEWAY)
    original = probe_transmit._wait

    def _wait(packets: Any, collector: Any, kind: Any) -> None:
        original(packets, collector, kind)
        if kind is ProbeKind.TELEMETRY:
            drop()

    monkeypatch.setattr(probe_transmit, "_wait", _wait)

    result = probe(daemon, *_NODES)

    assert result.exit_code == ExitCode.PROVISIONING
    assert _asked(daemon) == _every_port("deadbe01")
    assert pauses == []
    assert "not asked: Old 02: the connection to the gateway was lost" in result.stderr


# --- interrupts --------------------------------------------------------------------------


def _interrupt(_: Any = None) -> list[mesh_pb2.FromRadio]:
    signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGTERM)
    return []


@pytest.mark.parametrize("options", [(), ("--json",)])
def test_an_interrupt_records_the_nodes_that_were_done_and_names_the_others(
    probe: Callable[..., Result], env: dict[str, str], database: Path, options: tuple[str, ...]
) -> None:
    def _second(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        is_first = request.decoded.portnum == _Port.NODEINFO_APP
        return _everything(request) if is_first else _interrupt()

    daemon = _hills(n02=_second)

    result = probe(daemon, *_NODES, *options)

    assert result.exit_code == ExitCode.INTERRUPTED
    assert [_row(database, node).long_name for node in _NODES] == ["New 01", "Old 02", "Old 03"]
    assert len(_journal(env)) == 2
    assert "Old 02: not recorded (interrupted)" in result.stderr
    assert "not asked: Old 03: mesh was interrupted" in result.stderr
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    kept = {entry.node: bool(entry.recorded_in) for entry in read_asked(cache)}
    assert kept == {"deadbe01": True, "deadbe02": False}
    if options:
        document = _document(result)
        assert document["exit_code"] == ExitCode.INTERRUPTED
        one, two, three = document["results"]
        assert one["recorded"]
        assert (two["not_recorded"], two["not_asked"]) == ("interrupted", None)
        assert (three["answers"], three["not_asked"]) == ([], "mesh was interrupted")


def test_an_interrupt_in_the_pause_records_the_node_before_it(
    probe: Callable[..., Result], database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(probe_transmit, "_pause", lambda *_: _interrupt())
    daemon = _hills()

    result = probe(daemon, *_NODES[:2])

    assert result.exit_code == ExitCode.INTERRUPTED
    assert _asked(daemon) == _every_port("deadbe01")
    assert _row(database, "deadbe01").long_name == "New 01"
    assert "not asked: Old 02: mesh was interrupted" in result.stderr


# --- the hour's share --------------------------------------------------------------------


def _spend(env: dict[str, str], seconds: float) -> None:
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    (cache / "dm").mkdir(parents=True, exist_ok=True)
    assert write_journal(cache, (AirtimeCharge(time.time() - 600, "!deadbe77", seconds),))


def test_a_run_over_the_share_is_refused_before_anything_is_opened(
    probe: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("socket.create_connection", _never)
    _spend(env, 15.0)

    result = probe(None, *_NODES, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    document = _document(result)
    assert (document["sent"], document["exit_code"]) == (False, 5)
    [refusal] = document["refusals"]
    assert refusal["code"] == "budget_spent"
    assert "the first 2 of them fit now" in refusal["message"]
    assert len(_journal(env)) == 1


def _never(*_: object, **__: object) -> None:
    raise AssertionError("reached for the radio")


def test_a_gateway_with_a_slower_preset_refuses_the_whole_run(
    probe: Callable[..., Result], env: dict[str, str]
) -> None:
    template = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    text = template.read_text(encoding="utf-8")
    fast = text.replace("modem_preset: LONG_FAST", "modem_preset: SHORT_FAST")
    assert fast != text
    template.write_text(fast, encoding="utf-8")
    _spend(env, 15.0)
    daemon = _hills(preset=_LONG_FAST)

    result = probe(daemon, *_NODES, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []
    assert len(_journal(env)) == 1
    document = _document(result)
    assert (document["verdict"], document["sent"]) == ("refused", False)
    assert [refusal["code"] for refusal in document["refusals"]] == ["budget_spent"]


# --- which nodes -------------------------------------------------------------------------


def test_a_fleet_is_asked_without_its_gateway_and_its_archived_nodes(
    probe: Callable[..., Result],
) -> None:
    daemon = _hills()

    result = probe(daemon, "--fleet", "hills", "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _asked(daemon) == _every_port(*_NODES)
    left_out = {one["node"]: one["code"] for one in _document(result)["left_out_nodes"]}
    assert left_out == {"!deadbe04": "archived", "!deadbe0a": "gateway"}


@pytest.mark.parametrize(
    ("words", "code", "says"),
    [
        (("deadbe01", "deadbe11"), ExitCode.DATASOURCE, "!deadbe11 is not in the database"),
        (("deadbe01", "deadbe04"), ExitCode.PROVISIONING, "archived"),
        (("deadbe01", "deadbe0a"), ExitCode.PROVISIONING, "gateway_is_destination"),
        (("deadbe01", "deadbe02", "--max-nodes", "1"), ExitCode.CONFIG, "--max-nodes allows 1"),
        (("--fleet", "hills", "--max-nodes", "2"), ExitCode.CONFIG, "--max-nodes allows 2"),
        (("--fleet", "valley"), ExitCode.CONFIG, "There is no fleet 'valley'"),
        (("deadbe01", "--fleet", "hills"), ExitCode.CONFIG, "cannot be used together"),
        ((), ExitCode.CONFIG, "Say which node to ask"),
    ],
)
def test_a_list_that_cannot_be_asked_in_full_sends_nothing(
    probe: Callable[..., Result],
    env: dict[str, str],
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
    words: tuple[str, ...],
    code: ExitCode,
    says: str,
) -> None:
    monkeypatch.setattr("socket.create_connection", _never)
    before = db_fingerprint(database)

    result = probe(None, *words)

    assert result.exit_code == code, result.output
    assert says in result.output
    assert _journal(env) == []
    assert db_fingerprint(database) == before


def test_an_unknown_node_in_the_list_names_the_closest(probe: Callable[..., Result]) -> None:
    assert "deadbe01" in probe(None, "deadbe02", "deadbe11").stderr


def test_too_many_nodes_are_told_what_an_hour_is_enough_for(probe: Callable[..., Result]) -> None:
    said = probe(None, *_NODES, "--max-nodes", "2").stderr
    assert "about 4 nodes on LONG_FAST" in " ".join(said.split())


def test_as_many_nodes_as_allowed_are_asked(probe: Callable[..., Result]) -> None:
    result = probe(None, *_NODES, "--max-nodes", "3", transmit=False)
    assert result.exit_code == ExitCode.OK


def test_two_nodes_that_name_one_first_key_do_not_both_get_it(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    pauses: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """As two probes one after the other: the second meets the key the first one filed."""
    path = seed_db(
        nodes=[
            NodeRecord(node_id="deadbe01"),
            NodeRecord(node_id="deadbe02"),
            NodeRecord(node_id="deadbe0a", management=ManagementMode.TEMPLATE),
        ],
        keys=[
            KeyRecord(
                key_ref="deadbe0a_pub",
                owner_node_id="deadbe0a",
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(_GATEWAY_KEY).decode("ascii"),
            )
        ],
    )

    def _same(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        user = _user(f"{request.to:08x}")
        user.public_key = _KEYS["deadbe01"]
        return [_answer(request, user, sender=request.to)]

    daemon = _hills(listed={"deadbe02": _KEYS["deadbe01"]}, n01=_same, n02=_same)
    daemon.install(monkeypatch)
    words = ("--no-position", "--no-telemetry", "--json", "--transmit")

    result = invoke(runner, ["probe", *_NODES[:2], *_REACH, *words], env)

    assert _codes(result) == {"!deadbe01": 0, "!deadbe02": 5}
    conflict = _document(result)["results"][1]["key_conflict"]
    assert conflict["key_of_node"] == "deadbe01"
    assert [_row(path, node).long_name for node in _NODES[:2]] == ["New 01", ""]


def _refuses(error: int, sender: int) -> Callable[..., list[mesh_pb2.FromRadio]]:
    return lambda request: [_error(request, error, sender=sender)]


def test_a_refusal_of_the_gateway_ends_that_request_only(probe: Callable[..., Result]) -> None:
    too_large = _refuses(mesh_pb2.Routing.Error.TOO_LARGE, _GATEWAY)

    result = probe(_hills(n01=too_large), *_NODES[:2], "--json")

    assert _codes(result) == {"!deadbe01": 5, "!deadbe02": 0}
    assert _document(result)["sent"] is True


def test_a_gateway_without_airtime_left_ends_the_run_and_the_others_cost_nothing(
    probe: Callable[..., Result], env: dict[str, str], pauses: list[str]
) -> None:
    daemon = _hills(n01=_refuses(mesh_pb2.Routing.Error.DUTY_CYCLE_LIMIT, _GATEWAY))

    result = probe(daemon, *_NODES, "--json")

    assert _codes(result) == dict.fromkeys(("!deadbe01", "!deadbe02", "!deadbe03"), 5)
    assert _asked(daemon) == [("deadbe01", _Port.NODEINFO_APP)]
    assert (len(_journal(env)), pauses) == (1, [])
    second = _document(result)["results"][1]
    assert "the gateway refuses to transmit" in second["not_asked"]


def test_a_node_without_airtime_left_does_not_speak_for_the_gateway(
    probe: Callable[..., Result],
) -> None:
    daemon = _hills(n01=_refuses(mesh_pb2.Routing.Error.DUTY_CYCLE_LIMIT, 0xDEADBE01))
    probe(daemon, *_NODES[:2])
    assert _asked(daemon) == _every_port("deadbe01", "deadbe02")


@pytest.mark.parametrize("is_handed_over", [False, True])
def test_a_node_that_was_charged_and_not_asked_is_said_to_be_so(
    probe: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    is_handed_over: bool,
) -> None:
    daemon = _hills()
    original = probe_transmit._send

    def _send(iface: Any, packet: Any, payload: bytes, run: Any, *rest: Any, **more: Any) -> float:
        if run.request.target.node.hex == "deadbe02":
            run.is_sending = is_handed_over
            raise ConnectionFailedError("gone")
        return original(iface, packet, payload, run, *rest, **more)

    monkeypatch.setattr(probe_transmit, "_send", _send)

    result = probe(daemon, *_NODES[:2])

    assert _asked(daemon) == _every_port("deadbe01")
    assert len(_journal(env)) == 2
    said = " ".join(result.stderr.split())
    what = "it is not known whether its first request" if is_handed_over else "nothing"
    assert f"Old 02: {what} went out, but its airtime stays charged" in said
    assert said.count("stays charged to the journal") == 1

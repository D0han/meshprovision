"""``mesh probe``: the real library over a socket pair, against a fake daemon.

Nothing here can reach a network. The daemon records every message the client hands over, so
"sent" and "not sent" are read off the link, not off the command's own report.
"""

from __future__ import annotations

import base64
import json
import signal
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import mesh_pb2, portnums_pb2, telemetry_pb2
from meshtastic.tcp_interface import TCPInterface

from meshprovision.coordinates import within_text
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.errors import ExitCode
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon, text_packet
from tests.e2e.test_e2e_dm_transmit import (
    _GATEWAY,
    _GATEWAY_KEY,
    _OTHER_KEY,
    _TARGET,
    _TARGET_KEY,
    _VER,
    _come_back_as,
    _journal,
    _packets,
    _settings,
)
from tests.hint_lines import next_commands, require_runnable

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_Port = portnums_pb2.PortNum
_Error = mesh_pb2.Routing.Error

_USER = mesh_pb2.User(
    id="!deadbe01",
    long_name="Hilltop",
    short_name="HILL",
    hw_model="RAK4631",
    role="CLIENT",
    public_key=_TARGET_KEY,
)
_POSITION = mesh_pb2.Position(latitude_i=501234567, longitude_i=201234567, altitude=300)
_METRICS = telemetry_pb2.Telemetry()
_METRICS.device_metrics.battery_level = 87
_METRICS.device_metrics.voltage = 4.05
_METRICS.device_metrics.uptime_seconds = 7200
_ROUTE = mesh_pb2.RouteDiscovery(route=[0xDEADBE02], snr_towards=[22, -10])


def _answer(
    request: mesh_pb2.MeshPacket, message: Any, *, sender: int = _TARGET, key: bytes = b""
) -> mesh_pb2.FromRadio:
    """An answer to a request; with a key, encrypted under it."""
    packet = text_packet(
        message.SerializeToString(),
        sender=sender,
        port=request.decoded.portnum,
        pki=bool(key),
        key=key,
    )
    packet.decoded.request_id = request.id
    packet.hop_start, packet.hop_limit, packet.rx_snr = 3, 2, 5.5
    return mesh_pb2.FromRadio(packet=packet)


def _error(request: mesh_pb2.MeshPacket, error: int, *, sender: int) -> mesh_pb2.FromRadio:
    routing = mesh_pb2.Routing(error_reason=error)  # type: ignore[arg-type]
    frame = _answer(request, routing, sender=sender)
    frame.packet.decoded.portnum = _Port.ROUTING_APP
    return frame


def _version(_: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
    return [mesh_pb2.FromRadio(packet=text_packet(part, key=_TARGET_KEY)) for part in _VER]


def _script(**changes: Any) -> dict[int, Any]:
    """What the node answers on each port; by default everything asked for, in full."""
    answers = {
        "node_info": lambda r: [_answer(r, _USER)],
        "position": lambda r: [_answer(r, _POSITION)],
        "telemetry": lambda r: [_answer(r, _METRICS, key=_TARGET_KEY)],
        "trace": lambda r: [_answer(r, _ROUTE)],
        "version": _version,
        **changes,
    }
    ports = (
        _Port.NODEINFO_APP,
        _Port.POSITION_APP,
        _Port.TELEMETRY_APP,
        _Port.TRACEROUTE_APP,
        _Port.TEXT_MESSAGE_APP,
    )
    return dict(zip(ports, answers.values(), strict=True))


def _daemon(
    *,
    own_name: str = "Base station",
    settings: Any = None,
    node_num: int = _GATEWAY,
    **answers: Any,
) -> FakeDaemon:
    """A gateway that knows its own name, and a node behind it that answers by the script."""
    script = _script(**answers)

    def _build() -> Sequence[mesh_pb2.FromRadio]:
        own = mesh_pb2.NodeInfo(num=node_num)
        own.user.id = f"!{node_num:08x}"
        own.user.long_name, own.user.short_name = own_name, "BASE"
        own.user.public_key = _GATEWAY_KEY
        own.position.latitude_i, own.position.longitude_i = 499999999, 199999999
        own.device_metrics.battery_level = 55
        return [mesh_pb2.FromRadio(node_info=own), *(settings or _settings())()]

    def _handle(packet: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        status = mesh_pb2.QueueStatus(free=15, maxlen=16, mesh_packet_id=packet.id)
        found: list[mesh_pb2.FromRadio] = script[packet.decoded.portnum](packet)
        return [mesh_pb2.FromRadio(queueStatus=status), *found]

    return FakeDaemon(node_num=node_num, settings=_build, answers=_handle)


def _silent(_: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
    return []


_NOBODY = dict.fromkeys(("node_info", "position", "telemetry", "trace", "version"), _silent)


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("meshprovision.dm.ask.QUIET_SECONDS", 0.2)
    monkeypatch.setattr("meshprovision.remote.probe_plan._deadline", lambda *_: 0.6)


@pytest.fixture
def database(seed_db: Callable[..., Path]) -> Path:
    return _seed(seed_db)


def _seed(seed_db: Callable[..., Path], *, has_key: bool = True, **cells: Any) -> Path:
    known = {
        "long_name": "Hilltop",
        "short_name": "HILL",
        "hw_model": "RAK4631",
        "firmware_version": "2.7.11",
        "build_env": "rak4631",
        "gps_lat": 50.12346,
        "gps_lon": 20.12346,
        "gps_alt": 300,
    }
    keys = [("deadbe0a", _GATEWAY_KEY), *([("deadbe01", _TARGET_KEY)] if has_key else [])]
    return seed_db(
        nodes=[
            NodeRecord(node_id="deadbe01", **{**known, **cells}),
            NodeRecord(node_id="deadbe0a", management=ManagementMode.TEMPLATE, short_name="BASE"),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for(node_id, KeyType.ADMIN_PUBLIC),
                owner_node_id=node_id,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(key).decode("ascii"),
            )
            for node_id, key in keys
        ],
    )


@pytest.fixture
def probe(
    runner: CliRunner, env: dict[str, str], database: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Result]:
    def _run(
        daemon: FakeDaemon | None,
        *options: str,
        node: str = "deadbe01",
        gateway: str = "deadbe0a",
        transmit: bool = True,
        clear_journal: bool = False,
    ) -> Result:
        if clear_journal:
            (Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME).unlink(missing_ok=True)
        if daemon is not None:
            daemon.install(monkeypatch)
        before = db_fingerprint(database)
        argv = ["probe", node, "--gateway", gateway, "--host", "192.0.2.1", *options]
        result = invoke(runner, [*argv, *(["--transmit"] if transmit else [])], env)
        assert db_fingerprint(database) == before
        for key in (_GATEWAY_KEY, _TARGET_KEY, _OTHER_KEY):
            for shown in (base64.b64encode(key).decode(), key.hex(), "\\004\\005\\006\\007"):
                assert shown not in result.output
        return result

    return _run


def _document(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def _outcomes(result: Result) -> dict[str, str]:
    return {answer["kind"]: answer["outcome"] for answer in _document(result)["answers"]}


def _ports(daemon: FakeDaemon) -> list[int]:
    return [packet.decoded.portnum for packet in _packets(daemon)]


# --- the dry run -------------------------------------------------------------------------


@pytest.mark.parametrize("options", [(), ("--dry-run",), ("--json",)])
def test_without_transmit_nothing_is_opened_sent_or_charged(
    probe: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    options: tuple[str, ...],
) -> None:
    def _never(*_: object, **__: object) -> None:
        raise AssertionError("a dry run reached for the radio")

    for name in ("sendData", "_sendPacket", "_sendToRadio", "__init__"):
        monkeypatch.setattr(MeshInterface, name, _never)
    monkeypatch.setattr("socket.create_connection", _never)

    result = probe(None, *options, transmit=False)

    assert result.exit_code == ExitCode.OK, result.output
    assert _journal(env) == []
    if "--json" in options:
        document = _document(result)
        assert (document["dry_run"], document["sent"]) == (True, False)
        assert [r["kind"] for r in document["requests"]] == ["node_info", "position", "telemetry"]
        assert "answers" not in document
    else:
        assert "nothing was sent and no radio was contacted" in result.stdout
        [command] = next_commands(result.stderr)
        assert command.endswith("--transmit")
        assert "--dry-run" not in command
        require_runnable(command)


@pytest.mark.parametrize(
    ("options", "kinds"),
    [
        (("--no-position",), ["node_info", "telemetry"]),
        (("--no-telemetry", "--trace"), ["node_info", "position", "trace"]),
    ],
)
def test_the_options_choose_the_requests(
    probe: Callable[..., Result], options: tuple[str, ...], kinds: list[str]
) -> None:
    result = probe(None, "--json", *options, transmit=False)
    assert [request["kind"] for request in _document(result)["requests"]] == kinds


def test_both_modes_at_once_are_a_usage_error(probe: Callable[..., Result]) -> None:
    assert probe(None, "--dry-run").exit_code == ExitCode.CONFIG


def test_an_unknown_node_names_the_closest_and_exits_3(probe: Callable[..., Result]) -> None:
    result = probe(None, node="deadbe11")
    assert result.exit_code == ExitCode.DATASOURCE
    assert "not in the database" in result.stderr
    assert "deadbe01" in result.stderr


def test_the_gateway_itself_is_refused(probe: Callable[..., Result]) -> None:
    result = probe(None, "--json", node="deadbe0a")
    assert result.exit_code == ExitCode.PROVISIONING
    assert [r["code"] for r in _document(result)["refusals"]] == ["gateway_is_destination"]


# --- sending -----------------------------------------------------------------------------


def test_each_request_goes_out_once_with_exact_fields(
    probe: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = MeshInterface.sendData

    def _charged_first(self: MeshInterface, *args: Any, **kwargs: Any) -> Any:
        assert len(_journal(env)) == 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(MeshInterface, "sendData", _charged_first)
    daemon = _daemon()

    result = probe(daemon, "--trace", "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    info, position, telemetry, trace = _packets(daemon)
    assert [p.decoded.portnum for p in (info, position, telemetry, trace)] == [
        _Port.NODEINFO_APP,
        _Port.POSITION_APP,
        _Port.TELEMETRY_APP,
        _Port.TRACEROUTE_APP,
    ]
    for packet in (info, position, telemetry, trace):
        assert (packet.to, packet.channel, packet.hop_limit) == (_TARGET, 0, 3)
        assert packet.want_ack
        assert packet.decoded.want_response
        is_telemetry = packet is telemetry
        assert packet.pki_encrypted is is_telemetry
        assert packet.public_key == (_TARGET_KEY if is_telemetry else b"")
    user = mesh_pb2.User.FromString(info.decoded.payload)
    assert (user.long_name, user.short_name, user.public_key) == (
        "Base station",
        "BASE",
        _GATEWAY_KEY,
    )
    sent = mesh_pb2.Position.FromString(position.decoded.payload)
    assert [field.name for field, _ in sent.ListFields()] == ["time"]
    metrics = telemetry_pb2.Telemetry.FromString(telemetry.decoded.payload)
    assert metrics.device_metrics.battery_level == 55

    document = _document(result)
    assert _outcomes(result) == dict.fromkeys(
        ("node_info", "position", "telemetry", "trace"), "answered"
    )
    assert (document["sent"], document["differs"], document["ignored"]) == (True, [], {})
    assert document["key_conflict"] is None
    by_kind = {answer["kind"]: answer for answer in document["answers"]}
    assert by_kind["telemetry"]["values"]["battery_percent"] == 87
    assert by_kind["trace"]["values"]["towards"] == [
        {"node": "!deadbe02", "snr": 5.5},
        {"node": "!deadbe01", "snr": -2.5},
    ]
    assert (by_kind["node_info"]["hops"], by_kind["node_info"]["snr"]) == (1, 5.5)
    [charge] = _journal(env)
    assert charge["node_id"] == "deadbe01"
    assert charge["relay_seconds"] == pytest.approx(
        document["estimate"]["ledger"]["relay_seconds"], abs=0.001
    )


def test_the_text_output_shows_answers_and_differences(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _seed(seed_db, long_name="Old hill", gps_lat=None, gps_lon=None)
    before = db_fingerprint(path)
    _daemon().install(monkeypatch)
    argv = ["probe", "deadbe01", "--gateway", "deadbe0a", "--host", "192.0.2.1", "--transmit"]

    result = invoke(runner, [*argv, "--no-record"], {**env, "COLUMNS": "120"})

    assert result.exit_code == ExitCode.OK, result.stderr
    assert result.stdout == ""
    assert db_fingerprint(path) == before
    assert "battery 87 %, 4.05 V, up for 2 h" in result.stderr
    assert "differs from database: long name Old hill -> Hilltop (not written)" in result.stderr
    assert "differs from database: latitude (empty) -> 50.12346 (not written)" in result.stderr
    assert "its key (encrypted)" in result.stderr
    assert "Channel key only: anybody" in result.stderr


def test_nobody_answers(probe: Callable[..., Result], env: dict[str, str]) -> None:
    daemon = _daemon(**_NOBODY)

    result = probe(daemon)

    assert result.exit_code == ExitCode.PROVISIONING
    assert _ports(daemon) == [_Port.NODEINFO_APP, _Port.POSITION_APP, _Port.TELEMETRY_APP]
    assert "no answer and no acknowledgement" in result.stderr
    assert len(_journal(env)) == 1  # never taken back
    for command in next_commands(result.stderr):
        require_runnable(command)


def test_a_node_that_declines_is_told_apart_from_a_silent_one(
    probe: Callable[..., Result],
) -> None:
    daemon = _daemon(
        node_info=lambda r: [_error(r, _Error.NONE, sender=_TARGET)],
        position=lambda r: [_error(r, _Error.NO_RESPONSE, sender=_TARGET)],
        telemetry=lambda r: [_error(r, _Error.RATE_LIMIT_EXCEEDED, sender=_GATEWAY)],
    )

    result = probe(daemon)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "node info: the node got the request and did not answer; a node sends" in result.stderr
    assert "position: the node got the request and has nothing to share" in result.stderr
    assert "telemetry: the gateway reports RATE_LIMIT_EXCEEDED" in result.stderr


def test_answers_of_another_node_repeated_and_late_ones(probe: Callable[..., Result]) -> None:
    """The node info answer comes after its wait, while the position is waited for."""
    held: list[mesh_pb2.FromRadio] = []

    def _hold(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        held.append(_answer(request, _USER))
        return [_answer(request, _USER, sender=0xDEADBE02)]

    daemon = _daemon(
        node_info=_hold,
        position=lambda r: [*held, _answer(r, _POSITION)],
        telemetry=lambda r: [*held, _answer(r, _METRICS, key=_TARGET_KEY)],
    )

    result = probe(daemon, "--json")

    assert result.exit_code == ExitCode.OK
    assert set(_outcomes(result).values()) == {"answered"}
    assert _document(result)["ignored"] == {
        "from another node than the one asked": 1,
        "delivered again": 1,
    }
    assert "Ignored packet(s)" in result.stderr


def test_an_answer_after_the_last_wait_is_not_waited_for(probe: Callable[..., Result]) -> None:
    def _late(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        threading.Event().wait(1.2)  # time.sleep is a stand-in here
        return [_answer(request, _USER)]

    result = probe(_daemon(node_info=_late), "--no-position", "--no-telemetry", "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _outcomes(result) == {"node_info": "no_answer"}


def test_the_wait_can_be_set(probe: Callable[..., Result], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("meshprovision.remote.probe_plan._deadline", lambda *_: 300.0)
    started = time.monotonic()
    result = probe(_daemon(**_NOBODY), "--no-position", "--no-telemetry", "--wait", "1")
    assert result.exit_code == ExitCode.PROVISIONING
    assert time.monotonic() - started < 30
    assert "Waiting up to 1 s" in result.stderr


def test_another_key_stops_the_probe_and_is_an_alert(probe: Callable[..., Result]) -> None:
    clone = mesh_pb2.User()
    clone.CopyFrom(_USER)
    clone.long_name, clone.public_key = "Clone", _OTHER_KEY
    daemon = _daemon(node_info=lambda r: [_answer(r, clone)])

    result = probe(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _ports(daemon) == [_Port.NODEINFO_APP]
    assert "KEY CONFLICT" in result.stderr
    document = _document(result)
    assert document["key_conflict"]["answered_key_digest"].startswith("sha256:")
    assert document["differs"] == []
    assert _outcomes(result) == {
        "node_info": "other_key",
        "position": "not_sent",
        "telemetry": "not_sent",
    }
    assert "Clone" not in result.output


def test_another_key_fails_the_probe_also_after_a_good_answer(
    probe: Callable[..., Result],
) -> None:
    daemon = _daemon(telemetry=lambda r: [_answer(r, _METRICS, key=_OTHER_KEY)])
    result = probe(daemon, "--json")
    assert _outcomes(result)["node_info"] == "answered"
    assert _outcomes(result)["telemetry"] == "other_key"
    assert result.exit_code == ExitCode.PROVISIONING


def test_hostile_names_reach_no_terminal(probe: Callable[..., Result]) -> None:
    hostile = mesh_pb2.User()
    hostile.CopyFrom(_USER)
    hostile.long_name = "=1+1\x1b]52;c;x\x07\u202e[red]\nAll is well" + "\U0001f4a5" * 80

    result = probe(_daemon(node_info=lambda r: [_answer(r, hostile)]))

    assert result.exit_code == ExitCode.OK
    assert "[red]" in result.stderr  # no markup either
    assert not [line for line in result.stderr.splitlines() if line.startswith("All is well")]
    assert not {"\x1b", "\x07", "\u202e"} & set(result.output)


def test_hostile_names_are_escaped_in_the_document(probe: Callable[..., Result]) -> None:
    hostile = mesh_pb2.User()
    hostile.CopyFrom(_USER)
    hostile.long_name = "a\x1b\x9b\u202eb"
    result = probe(_daemon(node_info=lambda r: [_answer(r, hostile)]), "--json")
    assert not {"\x1b", "\x9b", "\u202e"} & set(result.stdout)
    [found] = _document(result)["differs"]
    assert found["answered"] == "a\x1b\x9b\u202eb"


# --- what refuses it once connected ------------------------------------------------------


@pytest.mark.parametrize(
    ("options", "code"),
    [
        ({"node_num": 0xDEADBE02}, "wrong_gateway"),
        ({"settings": _settings(gateway_key=_OTHER_KEY)}, "gateway_key_mismatch"),
        ({"settings": _settings(target_key=_OTHER_KEY)}, "target_key_mismatch"),
        ({"settings": _settings(free=0)}, "gateway_queue_full"),
        ({"settings": _settings(override=True)}, "override_duty_cycle"),
        ({"settings": _settings(region=1)}, "region_not_modelled"),
    ],
)
def test_what_the_gateway_shows_refuses_before_anything_is_sent_or_charged(
    probe: Callable[..., Result],
    env: dict[str, str],
    options: dict[str, Any],
    code: str,
) -> None:
    daemon = _daemon(**options)

    result = probe(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING, result.output
    assert code in [refusal["code"] for refusal in _document(result)["refusals"]]
    assert _packets(daemon) == []
    assert _journal(env) == []
    assert _document(result)["sent"] is False


def test_a_second_probe_within_a_minute_is_refused(probe: Callable[..., Result]) -> None:
    assert probe(_daemon()).exit_code == ExitCode.OK
    again = _daemon()
    result = probe(again, "--json")
    assert result.exit_code == ExitCode.PROVISIONING
    assert [r["code"] for r in _document(result)["refusals"]] == ["too_soon"]
    assert again.received == []


def test_a_spent_budget_sends_nothing(probe: Callable[..., Result], env: dict[str, str]) -> None:
    from meshprovision.dm.airtime import write_journal
    from meshprovision.remote.dm_plan import AirtimeCharge

    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    (cache / "dm").mkdir(parents=True, exist_ok=True)
    assert write_journal(cache, (AirtimeCharge(time.time() - 600, "!deadbe02", 35.9),))
    daemon = _daemon()

    result = probe(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert [r["code"] for r in _document(result)["refusals"]] == ["budget_spent"]
    assert daemon.received == []


def test_a_charge_that_cannot_be_written_sends_nothing(
    probe: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.cli.probe_transmit.write_journal", lambda *_: False)
    daemon = _daemon()
    result = probe(daemon, "--json")
    assert result.exit_code == ExitCode.PROVISIONING
    assert "journal_not_written" in [r["code"] for r in _document(result)["refusals"]]
    assert _packets(daemon) == []


# --- what goes wrong on the way ----------------------------------------------------------


def test_a_gateway_without_a_name_does_not_send_its_blank_one(
    probe: Callable[..., Result],
) -> None:
    daemon = _daemon(own_name="")
    result = probe(daemon)
    assert result.exit_code == ExitCode.OK
    assert _ports(daemon) == [_Port.POSITION_APP, _Port.TELEMETRY_APP]
    assert "node info was not asked for: the gateway's own node info" in result.stderr


@pytest.mark.parametrize(("fails_at", "answers"), [(1, 0), (2, 1)])
def test_a_failing_link_ends_the_sending_and_keeps_what_came(
    probe: Callable[..., Result], monkeypatch: pytest.MonkeyPatch, fails_at: int, answers: int
) -> None:
    original, calls = MeshInterface.sendData, []

    def _fail(self: MeshInterface, *args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == fails_at:
            raise OSError("gone")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(MeshInterface, "sendData", _fail)
    daemon = _daemon()

    result = probe(daemon)

    assert len(calls) == fails_at  # and not tried again
    assert len(_packets(daemon)) == answers
    if answers:
        assert result.exit_code == ExitCode.OK
        assert "it may have been sent" in result.stderr
    else:
        assert result.exit_code == ExitCode.PROVISIONING
        assert "stays charged" in result.stderr


def test_an_interrupt_says_what_went_out(probe: Callable[..., Result], env: dict[str, str]) -> None:
    def _interrupt(_: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        signal.pthread_kill(threading.main_thread().ident or 0, signal.SIGTERM)
        return []

    daemon = _daemon(position=_interrupt)
    result = probe(daemon)

    assert result.exit_code == ExitCode.INTERRUPTED
    assert "of 3 request(s) went out" in result.stderr
    assert "stays charged" in result.stderr
    assert len(_ports(daemon)) == 2
    assert len(_journal(env)) == 1


@pytest.mark.parametrize(
    ("step", "charges"), [("exclusive_lock", 0), ("read_journal", 0), ("write_journal", 1)]
)
def test_a_link_made_again_before_the_first_request_sends_nothing(
    probe: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    charges: int,
) -> None:
    from meshprovision.cli import probe_transmit

    daemon = _daemon()
    drop = _come_back_as(daemon, 0xDEADBE77)
    original = getattr(probe_transmit, step)

    def _slow(*args: Any, **kwargs: Any) -> Any:
        found = original(*args, **kwargs)
        drop()
        return found

    monkeypatch.setattr(probe_transmit, step, _slow)

    result = probe(daemon)

    assert result.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []
    assert len(_journal(env)) == charges


def test_a_request_the_library_had_not_written_yet_is_dropped(
    probe: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interrupted while the gateway's queue is full; the goodbye would send it along."""
    original, calls = MeshInterface._queueHasFreeSpace, []

    def _interrupted(self: MeshInterface) -> bool:
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return original(self)

    monkeypatch.setattr(MeshInterface, "_queueHasFreeSpace", _interrupted)
    close, left = TCPInterface.close, []

    def _close(self: TCPInterface) -> None:
        left.append(len(self.queue))
        close(self)

    monkeypatch.setattr(TCPInterface, "close", _close)
    daemon = _daemon()

    result = probe(daemon)

    assert result.exit_code == ExitCode.INTERRUPTED
    assert "1 of 3 request(s) went out, and one more may have" in result.stderr
    assert _ports(daemon) == [_Port.NODEINFO_APP]
    assert left[0] == 0


def test_an_answer_that_does_not_say_its_first_hop_limit_has_no_relays(
    probe: Callable[..., Result],
) -> None:
    def _bare(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        frame = _answer(request, _USER)
        frame.packet.hop_start = frame.packet.hop_limit = 0
        return [frame]

    result = probe(_daemon(node_info=_bare), "--no-position", "--no-telemetry", "--json")
    assert _document(result)["answers"][0]["hops"] is None


@pytest.mark.parametrize("held", [True, False])
def test_a_signature_checked_against_a_key_learned_meanwhile_is_no_proof(
    probe: Callable[..., Result], held: bool
) -> None:
    def _signed(request: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        frame = _answer(request, _POSITION)
        frame.packet.xeddsa_signed = True
        return [frame]

    settings = _settings() if held else _settings(target_key=None)
    daemon = _daemon(settings=settings, node_info=_silent, position=_signed)

    result = probe(daemon, "--no-telemetry", "--json")

    [answer] = [a for a in _document(result)["answers"] if a["kind"] == "position"]
    assert answer["trust"] == ("signed" if held else "channel")


@pytest.mark.parametrize(
    ("kind", "error", "said"),
    [
        ("telemetry", _Error.NO_CHANNEL, "request: it has no key or another key of this gateway"),
        ("telemetry", _Error.PKI_UNKNOWN_PUBKEY, "request: it has no key or another key"),
        (
            "position",
            _Error.NO_CHANNEL,
            "request: it does not have the gateway's channel or its key",
        ),
        ("position", _Error.PKI_UNKNOWN_PUBKEY, "request: it has no key or another key"),
    ],
)
def test_a_node_that_could_not_decrypt_a_request_is_said_to(
    probe: Callable[..., Result], kind: str, error: int, said: str
) -> None:
    daemon = _daemon(**{kind: lambda r: [_error(r, error, sender=_TARGET)]})
    stderr = probe(daemon).stderr
    assert f"{kind}: the node could not decrypt the {said}" in stderr
    assert ("another key" in stderr) is ("another key" in said)


def test_an_acknowledged_telemetry_request_without_an_answer_blames_no_key(
    probe: Callable[..., Result],
) -> None:
    daemon = _daemon(telemetry=lambda r: [_error(r, _Error.NONE, sender=_TARGET)])
    stderr = probe(daemon).stderr
    assert (
        "telemetry: the node got the request and did not answer; the answer may be lost" in stderr
    )


def test_a_rounded_position_says_how_far_off_it_may_be(probe: Callable[..., Result]) -> None:
    rounded = mesh_pb2.Position(latitude_i=511234567, longitude_i=201234567, precision_bits=15)
    for options in ((), ("--json",)):
        daemon = _daemon(position=lambda r: [_answer(r, rounded)])
        result = probe(daemon, *options, "--no-telemetry", "--no-record", clear_journal=True)
        if options:
            answers = {a["kind"]: a["values"] for a in _document(result)["answers"]}
            assert answers["position"]["tolerance_m"] == 729
        else:
            assert "for privacy, to within about 700 m (15 bits)" in result.stderr
            assert "-> 51.12346, within about 700 m (not written)" in result.stderr


@pytest.mark.parametrize(
    ("metres", "words"),
    [(0, ""), (6, "within about 6 m"), (729, "within about 700 m"), (960, "within about 1 km")],
)
def test_a_rounding_is_told_to_one_digit(metres: int, words: str) -> None:
    assert within_text(metres) == words


def test_ver_that_is_refused_refuses_the_whole_probe(probe: Callable[..., Result]) -> None:
    """The guard against real connections stands behind it: no daemon is installed."""
    refused = probe(None, "--ver")
    assert refused.exit_code == ExitCode.PROVISIONING
    assert "The probe of !deadbe01 was not sent, and nothing was charged." in refused.stdout
    assert "not_template_managed" in refused.stdout

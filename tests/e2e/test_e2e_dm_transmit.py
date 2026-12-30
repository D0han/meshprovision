"""``mesh dm ask --transmit``: the real library over a socket pair, against a fake daemon.

Nothing here can reach a network. The daemon records every message the client hands over, so
"sent" and "not sent" are read off the link, not off the command's own report.
"""

from __future__ import annotations

import base64
import json
import os
import re
import signal
import socket
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import CliRunner
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import config_pb2, mesh_pb2, portnums_pb2

from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm import airtime
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.errors import ExitCode
from meshprovision.provisioning import connection
from meshprovision.provisioning.fromradio_capture import PacketLog
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon, text_packet

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from click.testing import Result

pytestmark = pytest.mark.e2e

_GATEWAY = 0xDEADBE0A
_TARGET = 0xDEADBE01
_GATEWAY_KEY = bytes(range(32))
_TARGET_KEY = bytes(range(1, 33))
_OTHER_KEY = bytes(range(2, 34))
_REPLIES = Path(__file__).parents[1] / "unit" / "dm_replies"
_VER: list[str] = json.loads((_REPLIES / "ver-1.json").read_text(encoding="utf-8"))["parts"]

_LoRa = config_pb2.Config.LoRaConfig


def _settings(
    *,
    gateway_key: bytes = _GATEWAY_KEY,
    target_key: bytes | None = _TARGET_KEY,
    region: int = _LoRa.RegionCode.EU_868,
    preset: int = _LoRa.ModemPreset.SHORT_FAST,
    use_preset: bool = True,
    override: bool = False,
    hop_limit: int = 3,
    free: int | None = None,
) -> Callable[[], Sequence[mesh_pb2.FromRadio]]:
    """What the gateway reports; ``target_key=None`` leaves the asked node out of its list."""

    def _build() -> list[mesh_pb2.FromRadio]:
        lora = mesh_pb2.FromRadio()
        lora.config.lora.region = region  # type: ignore[assignment]
        lora.config.lora.modem_preset = preset  # type: ignore[assignment]
        lora.config.lora.use_preset = use_preset
        lora.config.lora.override_duty_cycle = override
        lora.config.lora.hop_limit = hop_limit
        security = mesh_pb2.FromRadio()
        security.config.security.public_key = gateway_key
        frames = [lora, security]
        if target_key is not None:
            node = mesh_pb2.NodeInfo(num=_TARGET)
            node.user.id = "!deadbe01"
            node.user.public_key = target_key
            frames.append(mesh_pb2.FromRadio(node_info=node))
        if free is not None:
            status = mesh_pb2.QueueStatus(free=free, maxlen=16)
            frames.append(mesh_pb2.FromRadio(queueStatus=status))
        return frames

    return _build


def _reply(text: str | bytes, *, key: bytes = _TARGET_KEY, **packet: Any) -> mesh_pb2.FromRadio:
    message = text_packet(text, **packet)
    message.public_key = key
    return mesh_pb2.FromRadio(packet=message)


def _routing(request: mesh_pb2.MeshPacket, error: int, *, sender: int) -> mesh_pb2.FromRadio:
    payload = mesh_pb2.Routing(error_reason=error).SerializeToString()  # type: ignore[arg-type]
    port = portnums_pb2.PortNum.ROUTING_APP
    message = text_packet(payload, sender=sender, port=port, pki=False)
    message.decoded.request_id = request.id
    return mesh_pb2.FromRadio(packet=message)


def _daemon(
    *answers: mesh_pb2.FromRadio | Callable[[mesh_pb2.MeshPacket], mesh_pb2.FromRadio],
    **options: Any,
) -> FakeDaemon:
    """A gateway that confirms the packet, then delivers ``answers``."""

    def _answer(packet: mesh_pb2.MeshPacket) -> list[mesh_pb2.FromRadio]:
        status = mesh_pb2.QueueStatus(free=15, maxlen=16, mesh_packet_id=packet.id)
        return [
            mesh_pb2.FromRadio(queueStatus=status),
            *(a if isinstance(a, mesh_pb2.FromRadio) else a(packet) for a in answers),
        ]

    return FakeDaemon(**{"settings": _settings(), "answers": _answer, **options})


@pytest.fixture(autouse=True)
def _short_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Close a reply after 0.3 s, and give up after 1 s; the real times are in unit tests."""
    monkeypatch.setattr("meshprovision.dm.ask.QUIET_SECONDS", 0.3)
    monkeypatch.setattr("meshprovision.dm.ask.PAGE_QUIET_SECONDS", 0.6)
    monkeypatch.setattr("meshprovision.remote.dm_plan.deadline_seconds", lambda *_, **__: 1.0)


@pytest.fixture
def database(seed_db: Callable[..., Path]) -> Path:
    return _seed(seed_db)


def _seed(
    seed_db: Callable[..., Path],
    *,
    build_env: str = "rak4631-tiny-router",
    updated: datetime | None = None,
) -> Path:
    return seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                management=ManagementMode.TEMPLATE,
                firmware_version="2.8.4.2612262108",
                build_env=build_env,
                last_updated_ts=updated,
                authorized_admin_keys=("deadbe0a_pub",),
            ),
            NodeRecord(
                node_id="deadbe0a",
                management=ManagementMode.TEMPLATE,
                firmware_version="2.8.4",
            ),
        ],
        keys=[
            KeyRecord(
                key_ref=ref_for(node_id, KeyType.ADMIN_PUBLIC),
                owner_node_id=node_id,
                key_type=KeyType.ADMIN_PUBLIC,
                key_value=base64.b64encode(key).decode("ascii"),
            )
            for node_id, key in (("deadbe0a", _GATEWAY_KEY), ("deadbe01", _TARGET_KEY))
        ],
    )


@pytest.fixture
def ask(
    runner: CliRunner, env: dict[str, str], database: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Result]:
    def _run(
        daemon: FakeDaemon, *options: str, command: str = "ver", before: tuple[str, ...] = ()
    ) -> Result:
        daemon.install(monkeypatch)
        fingerprint = db_fingerprint(database)
        argv = [*before, "dm", "ask", "deadbe01", command, "--gateway", "deadbe0a"]
        argv += ["--host", "192.0.2.1", "--transmit", *options]
        # test_e2e_dm_ask_record.py has what a reply changes in the database.
        result = invoke(runner, argv, {**env, "MESHPROVISION_NO_AUTO_RECORD": "1"})
        assert db_fingerprint(database) == fingerprint
        for key in (_GATEWAY_KEY, _TARGET_KEY, _OTHER_KEY):
            for shown in (base64.b64encode(key).decode(), key.hex(), "\\004\\005\\006\\007"):
                assert shown not in result.output
        return result

    return _run


def _packets(daemon: FakeDaemon) -> list[mesh_pb2.MeshPacket]:
    kinds = daemon.sent()
    assert set(kinds) <= {"want_config_id", "heartbeat", "disconnect", "packet"}
    return [message.packet for message in daemon.received if message.HasField("packet")]


def _journal(env: dict[str, str]) -> list[dict[str, Any]]:
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME
    if not path.exists():
        return []
    charges: list[dict[str, Any]] = json.loads(path.read_text())["charges"]
    return charges


def _stored(env: dict[str, str]) -> list[dict[str, Any]]:
    directory = Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies"
    return [json.loads(path.read_text()) for path in sorted(directory.glob("*.json"))]


def _document(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


def _codes(document: dict[str, Any]) -> list[str]:
    return [finding["code"] for finding in document["refusals"]]


def test_one_packet_is_sent_with_exact_fields_and_the_reply_is_stored_and_parsed(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    original = MeshInterface.sendData

    def _record(self: MeshInterface, *args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        assert len(_journal(env)) == 1  # charged before it is sent
        return original(self, *args, **kwargs)

    monkeypatch.setattr(MeshInterface, "sendData", _record)
    daemon = _daemon(*(_reply(part) for part in _VER))

    result = ask(daemon, "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert calls == [
        (
            (b"!ver",),
            {
                "destinationId": _TARGET,
                "portNum": portnums_pb2.PortNum.TEXT_MESSAGE_APP,
                "wantAck": True,
                "pkiEncrypted": True,
                "publicKey": _TARGET_KEY,
            },
        )
    ]
    [packet] = _packets(daemon)
    assert packet.to == _TARGET
    assert packet.decoded.portnum == portnums_pb2.PortNum.TEXT_MESSAGE_APP
    assert packet.decoded.payload == b"!ver"
    assert (packet.want_ack, packet.pki_encrypted, packet.public_key) == (True, True, _TARGET_KEY)
    assert packet.hop_limit == 3  # the gateway's own setting
    assert packet.channel == 0
    assert not packet.decoded.want_response

    document = _document(result)
    assert (document["dry_run"], document["sent"], document["outcome"]) == (False, True, "reply")
    assert document["node"] == "!deadbe01"
    assert document["gateway"]["node"] == "!deadbe0a"
    assert document["command"] == "ver"
    assert (document["refusals"], document["nak"]) == ([], None)
    assert document["parts"] == _VER
    assert document["parsed"]["parser"] == "ver/1"
    assert document["estimate"]["preset"] == "SHORT_FAST"  # the gateway's, not the template's
    [stored] = _stored(env)
    assert (stored["node_id"], stored["command"], stored["parts"]) == ("deadbe01", "ver", _VER)
    assert document["reply_id"].startswith("deadbe01-")

    [charge] = _journal(env)
    assert charge["node_id"] == "deadbe01"
    assert charge["relay_seconds"] == pytest.approx(0.236, abs=0.001)
    assert abs(charge["time"] - time.time()) < 60
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME
    assert path.stat().st_mode & 0o777 == 0o600


def test_the_text_output_shows_the_reply_and_leaves_stdout_empty(
    ask: Callable[..., Result],
) -> None:
    result = ask(_daemon(_reply("one\x1b[2J"), _reply("two")), command="help")

    assert result.exit_code == ExitCode.OK, result.stderr  # a reply counts, parsed or not
    assert result.stdout == ""
    assert "replied to !help with 2 message(s)" in result.stderr
    assert "\x1b" not in result.stderr
    assert "two" in result.stderr
    assert "format not known" in result.stderr


def test_an_unconfirmed_packet_is_not_handed_over_again(ask: Callable[..., Result]) -> None:
    refused = mesh_pb2.QueueStatus(res=1, free=15, maxlen=16)
    daemon = _daemon(answers=lambda _: [mesh_pb2.FromRadio(queueStatus=refused)])

    result = ask(daemon)

    assert result.exit_code == ExitCode.PROVISIONING
    assert len(_packets(daemon)) == 1


def test_it_is_not_sent_again_after_a_lost_connection(ask: Callable[..., Result]) -> None:
    def _drop(conn: socket.socket) -> None:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if any(message.HasField("packet") for message in daemon.received):
                break
            time.sleep(0.01)

    daemon = _daemon(answers=lambda _: [], connections=2)
    original = daemon._serve

    def _serve(conn: socket.socket) -> None:
        if len(daemon._threads) > 1:
            original(conn)
            return
        watcher = threading.Thread(
            target=lambda: (_drop(conn), time.sleep(0.2), conn.shutdown(socket.SHUT_RDWR)),
            daemon=True,
        )
        watcher.start()
        original(conn)

    daemon._serve = _serve  # type: ignore[method-assign]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("meshprovision.remote.dm_plan.deadline_seconds", lambda *_, **__: 2.5)
        result = ask(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _document(result)["outcome"] == "no_reply"
    assert len(_packets(daemon)) == 1
    assert "was made again" in result.stderr


@pytest.mark.parametrize(
    ("settings", "codes"),
    [
        (_settings(gateway_key=_OTHER_KEY), ["gateway_key_mismatch"]),
        (_settings(gateway_key=b""), ["gateway_key_mismatch"]),
        (_settings(target_key=None), ["target_unknown_to_gateway"]),
        (_settings(target_key=_OTHER_KEY), ["target_key_mismatch"]),
        (_settings(target_key=b""), ["target_key_mismatch"]),
        (_settings(free=0), ["gateway_queue_full"]),
        (_settings(region=_LoRa.RegionCode.US), ["region_not_modelled"]),
        (_settings(use_preset=False), ["preset_not_modelled"]),
        (_settings(override=True), ["override_duty_cycle"]),
        (
            _settings(region=_LoRa.RegionCode.US, gateway_key=_OTHER_KEY, target_key=_OTHER_KEY),
            ["region_not_modelled", "gateway_key_mismatch", "target_key_mismatch"],
        ),
    ],
)
def test_a_gateway_that_does_not_match_sends_and_charges_nothing(
    ask: Callable[..., Result], env: dict[str, str], settings: Any, codes: list[str]
) -> None:
    daemon = _daemon(settings=settings)

    result = ask(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []
    assert _journal(env) == []
    document = _document(result)
    assert _codes(document) == codes
    assert (document["dry_run"], document["sent"], document["outcome"]) == (
        False,
        False,
        "not_sent",
    )
    assert (document["parts"], document["parsed"]) == ([], None)
    assert "the template" not in " ".join(f["message"] for f in document["refusals"])


def test_another_node_than_the_gateway_is_refused(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    daemon = _daemon(node_num=0xDEADBE02)

    result = ask(daemon)

    assert result.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []
    assert _journal(env) == []
    assert "wrong_gateway" in result.stdout
    assert "!deadbe02" in result.stdout
    assert "was not sent, and nothing was charged" in " ".join(result.stdout.split())


def test_an_offline_refusal_opens_nothing(ask: Callable[..., Result], env: dict[str, str]) -> None:
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME
    path.parent.mkdir(parents=True, mode=0o700)
    path.parent.parent.chmod(0o700)
    charge = {"time": time.time() - 5, "node_id": "deadbe01", "relay_seconds": 36.0}
    path.write_text(json.dumps({"version": 1, "charges": [charge]}))
    daemon = _daemon()

    result = ask(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert daemon.received == []
    assert _codes(_document(result)) == ["budget_spent", "too_soon"]
    assert _document(result)["outcome"] == "not_sent"
    assert _journal(env) == [charge]
    assert "nothing was opened" in ask(daemon).stdout


def test_the_charge_of_one_command_holds_back_the_next(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    assert ask(_daemon(_reply("x"))).exit_code == ExitCode.OK
    second = _daemon(_reply("x"))

    result = ask(second, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _codes(_document(result)) == ["too_soon"]
    assert second.received == []
    assert len(_journal(env)) == 1


def test_a_command_another_run_charged_while_connecting_counts(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME
    settings = _settings()

    def _meanwhile() -> Sequence[mesh_pb2.FromRadio]:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        charge = {"time": time.time(), "node_id": "deadbe01", "relay_seconds": 1.0}
        path.write_text(json.dumps({"version": 1, "charges": [charge]}))
        return settings()

    daemon = _daemon(settings=_meanwhile)

    result = ask(daemon, "--json")

    assert _codes(_document(result)) == ["too_soon"]
    assert _packets(daemon) == []
    assert len(_journal(env)) == 1


@pytest.mark.parametrize("how", ["write", "lock"])
def test_without_a_written_journal_nothing_is_sent(
    ask: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    if how == "write":
        monkeypatch.setattr("meshprovision.dm.airtime.write_json", lambda *_, **__: False)
    else:
        lock = Path(env["MESHPROVISION_CACHE_DIR"]) / f"{JOURNAL_FILENAME}.lock"
        lock.mkdir(parents=True)
        lock.parent.parent.chmod(0o700)
    daemon = _daemon()

    result = ask(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _codes(_document(result)) == ["journal_not_written"]
    assert _packets(daemon) == []


def test_only_the_reply_is_taken_and_a_text_under_another_key_is_reported(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    daemon = _daemon(
        _reply("forged", key=_OTHER_KEY),
        _reply("no-key", key=b""),
        _reply("in-clear", pki=False),
        _reply("yesterday", age=86_400),
        _reply("no-clock", age=None),
        _reply("somebody", sender=0xDEADBE99),
        _reply("elsewhere", to=0xDEADBE02),
        _reply("   "),
        _reply("the reply"),
    )

    result = ask(daemon, "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _document(result)["parts"] == ["the reply"]
    assert [d["parts"] for d in _stored(env)] == [["the reply"]]
    flat = " ".join(result.stderr.split())
    assert "2 encrypted with another key than the recorded one" in flat
    assert "1 not PKI-encrypted" in flat
    assert "1 received before the command was sent, by the gateway's clock" in flat
    assert "1 without a receive time" in flat
    assert "forged" not in result.output


def test_only_forged_texts_are_no_reply(ask: Callable[..., Result], env: dict[str, str]) -> None:
    result = ask(_daemon(_reply("forged", key=_OTHER_KEY)), "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _document(result)["outcome"] == "no_reply"
    assert _document(result)["sent"] is True
    assert _stored(env) == []


def test_a_text_that_waited_in_the_gateway_is_not_the_reply(
    ask: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dated within the tolerance, but delivered before the command was sent."""
    waited = text_packet("waited")
    waited.public_key = _TARGET_KEY
    arrived = threading.Event()
    monkeypatch.setattr(
        "meshprovision.cli.dm_transmit.read_journal", lambda _: arrived.wait(0.5) or ()
    )

    result = ask(_daemon(packets=lambda: [waited]), "--json")

    assert _document(result)["outcome"] == "no_reply"


def test_a_routing_error_is_a_nak_and_ends_the_wait_when_the_gateway_reports_it(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.remote.dm_plan.deadline_seconds", lambda *_, **__: 60.0)
    error = mesh_pb2.Routing.Error.PKI_FAILED
    daemon = _daemon(lambda packet: _routing(packet, error, sender=_GATEWAY))
    began = time.monotonic()

    result = ask(daemon, "--json")

    assert time.monotonic() - began < 30
    assert result.exit_code == ExitCode.PROVISIONING
    assert (_document(result)["outcome"], _document(result)["nak"]) == ("nak", "PKI_FAILED")
    assert len(_journal(env)) == 1  # never refunded


def test_a_routing_error_from_the_mesh_does_not_stop_a_reply(ask: Callable[..., Result]) -> None:
    error = mesh_pb2.Routing.Error.NO_CHANNEL
    daemon = _daemon(lambda packet: _routing(packet, error, sender=0xDEADBE99), _reply("x"))

    result = ask(daemon, "--json")

    assert result.exit_code == ExitCode.OK
    assert _document(result)["outcome"] == "reply"


def test_an_error_for_another_packet_is_nothing(ask: Callable[..., Result]) -> None:
    def _other(packet: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        frame = _routing(packet, mesh_pb2.Routing.Error.NO_CHANNEL, sender=_GATEWAY)
        frame.packet.decoded.request_id = packet.id ^ 1
        return frame

    result = ask(_daemon(_other), "--json")

    assert _document(result)["outcome"] == "no_reply"


def test_an_acknowledgement_without_a_reply_is_said(ask: Callable[..., Result]) -> None:
    error = mesh_pb2.Routing.Error.NONE
    daemon = _daemon(lambda packet: _routing(packet, error, sender=_TARGET))

    result = ask(daemon)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "though it acknowledged !ver" in " ".join(result.stderr.split())


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupt_after_the_send_keeps_the_charge_and_says_it_was_sent(
    ask: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    signum: signal.Signals,
) -> None:
    monkeypatch.setattr("meshprovision.dm.ask.QUIET_SECONDS", 30.0)
    monkeypatch.setattr("meshprovision.remote.dm_plan.deadline_seconds", lambda *_, **__: 30.0)
    from meshprovision.dm.ask import Answer

    add = Answer.add

    def _add(self: Answer, *args: Any, **kwargs: Any) -> None:
        add(self, *args, **kwargs)
        os.kill(os.getpid(), signum)

    monkeypatch.setattr(Answer, "add", _add)
    daemon = _daemon(_reply("half"))

    result = ask(daemon)

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    assert len(_packets(daemon)) == 1
    assert len(_journal(env)) == 1
    assert "!ver was sent, and stays charged" in " ".join(result.stderr.split())
    assert [d["parts"] for d in _stored(env)] == [["half"]]


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
def test_a_failure_while_sending_keeps_the_charge_and_is_not_repeated(
    ask: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    error: type[BaseException],
) -> None:
    calls = []

    def _fail(*_: object, **__: object) -> None:
        calls.append(1)
        raise error

    monkeypatch.setattr(MeshInterface, "sendData", _fail)

    result = ask(_daemon())

    expected = ExitCode.INTERRUPTED if error is KeyboardInterrupt else ExitCode.PROVISIONING
    assert result.exit_code == expected, result.stderr
    assert calls == [1]
    assert len(_journal(env)) == 1
    assert "may have been sent" in " ".join(result.stderr.split())


def test_a_reply_that_cannot_be_stored_is_printed_before_the_failure(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    replies = Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies"
    replies.parent.mkdir(parents=True, mode=0o700)
    replies.parent.parent.chmod(0o700)
    replies.write_text("in the way")

    result = ask(_daemon(_reply("kept")), "--json")

    assert result.exit_code == ExitCode.DATASOURCE
    assert _document(result)["parts"] == ["kept"]
    assert _document(result)["reply_id"] is None


def test_an_interrupted_reply_that_cannot_be_stored_is_said_to_be_lost(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    replies = Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies"
    replies.parent.mkdir(parents=True, mode=0o700)
    replies.parent.parent.chmod(0o700)
    replies.write_text("in the way")
    from meshprovision.dm.ask import Answer

    add = Answer.add

    def _add(self: Answer, *args: Any, **kwargs: Any) -> None:
        add(self, *args, **kwargs)
        raise KeyboardInterrupt

    monkeypatch.setattr(Answer, "add", _add)

    result = ask(_daemon(_reply("half")))

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    assert "is lost" in result.stderr


def test_a_closed_stderr_fails_the_run_after_storing(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.cli.common.CliContext.stderr_closed", True)

    result = ask(_daemon(_reply("text")))

    assert result.exit_code == ExitCode.ERROR
    assert [d["parts"] for d in _stored(env)] == [["text"]]


def test_no_connection_charges_nothing(ask: Callable[..., Result], env: dict[str, str]) -> None:
    result = ask(_daemon(connections=0))

    assert result.exit_code == ExitCode.PROVISIONING
    assert "Failed to connect over TCP" in result.stderr
    assert _journal(env) == []


def test_the_loudest_logging_shows_no_key(ask: Callable[..., Result]) -> None:
    result = ask(_daemon(_reply("x")), before=("-vvv",))

    assert result.exit_code == ExitCode.OK
    assert re.search(r"public_?key: \"", result.output, flags=re.IGNORECASE) is None


@pytest.mark.parametrize(
    ("command", "fixture", "charge"),
    [("ver", "ver-1", 0.236), ("help", "help-1", 0.188), ("ota", "ota-1-ready", 0.193)],
)
def test_every_command_is_sent_once_as_its_own_text(
    ask: Callable[..., Result], env: dict[str, str], command: str, fixture: str, charge: float
) -> None:
    parts = json.loads((_REPLIES / f"{fixture}.json").read_text(encoding="utf-8"))["parts"]
    daemon = _daemon(*map(_reply, parts))

    result = ask(daemon, "--json", command=command)

    assert result.exit_code == ExitCode.OK, result.stderr
    [packet] = _packets(daemon)
    assert packet.decoded.payload == f"!{command}".encode()
    document = _document(result)
    assert document["parsed"]["parser"] == f"{command}/1"
    assert document["missing_pages"] is None
    assert [d["parts"] for d in _stored(env)] == [parts]
    assert [c["relay_seconds"] for c in _journal(env)] == [pytest.approx(charge, abs=0.001)]


_DIRECTS: list[str] = json.loads((_REPLIES / "directs-1.json").read_text(encoding="utf-8"))["parts"]


def test_directs_is_charged_for_three_pages_and_over_once_all_are_there(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("QUIET_SECONDS", "PAGE_QUIET_SECONDS"):
        monkeypatch.setattr(f"meshprovision.dm.ask.{name}", 60.0)
    monkeypatch.setattr("meshprovision.remote.dm_plan.deadline_seconds", lambda *_, **__: 60.0)
    daemon = _daemon(*map(_reply, reversed(_DIRECTS)))
    began = time.monotonic()

    result = ask(daemon, "--json", command="directs")

    assert time.monotonic() - began < 30
    assert result.exit_code == ExitCode.OK, result.stderr
    [packet] = _packets(daemon)
    assert packet.decoded.payload == b"!directs"
    document = _document(result)
    assert document["requests"][0]["reply_bytes"] == [199, 199, 199]
    assert document["parsed"]["fields"]["complete"] is True
    assert document["missing_pages"] == []
    [charge] = _journal(env)
    assert charge["relay_seconds"] == pytest.approx(0.544, abs=0.001)
    assert "did not come" not in result.stderr


def test_directs_with_a_clock_token_is_read_with_its_rows(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    """The format of the first live run: ten neighbours on two pages."""
    path = _REPLIES / "directs-1-clock.json"
    parts = json.loads(path.read_text(encoding="utf-8"))["parts"]

    result = ask(_daemon(*map(_reply, parts)), command="directs")

    assert result.exit_code == ExitCode.OK, result.stderr
    lines = result.stderr.splitlines()
    assert "  read as directs/1:" in lines
    assert "    !0001dddd NodI -1.5 ?" in lines
    for field in ("pages_received: 1, 2", "neighbor_count: 10", "neighbors: 10 listed"):
        assert f"    {field}" in lines
    assert "    header_tokens: clk?" in lines
    assert "not read" not in result.stderr
    assert "did not come" not in result.stderr
    assert len(_journal(env)) == 1  # two pages are within the three charged


def test_a_missing_page_is_named_and_the_rest_is_kept(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    result = ask(_daemon(_reply(_DIRECTS[1])), command="directs")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "Page(s) 1 of the reply did not come" in " ".join(result.stderr.split())
    assert [d["parts"] for d in _stored(env)] == [[_DIRECTS[1]]]


def test_the_missing_pages_are_in_the_document(ask: Callable[..., Result]) -> None:
    result = ask(_daemon(_reply("DIR 2/3 n=0")), "--json", command="directs")

    assert _document(result)["missing_pages"] == [1, 3]
    assert "Page(s) 1, 3 of the reply did not come" in " ".join(result.stderr.split())


def _all_pages(pages: int) -> FakeDaemon:
    return _daemon(*(_reply(f"DIR {page}/{pages} n=0") for page in range(1, pages + 1)))


_PAGE = 0.162944
"""What a page of 199 B costs a relay on SHORT_FAST, in seconds."""


@pytest.mark.parametrize("pages", [3, 4, 6, 9])
def test_pages_beyond_the_three_charged_are_charged_afterwards(
    ask: Callable[..., Result], env: dict[str, str], pages: int
) -> None:
    result = ask(_all_pages(pages), command="directs")

    assert result.exit_code == ExitCode.OK, result.stderr
    first, *extra = _journal(env)
    assert first["relay_seconds"] == pytest.approx(0.544256, abs=5e-6)
    assert [c["relay_seconds"] for c in extra] == (
        [pytest.approx(min(pages - 3, 3) * _PAGE, abs=5e-6)] if pages > 3 else []
    )
    assert all((c["node_id"], c["time"] >= first["time"]) == ("deadbe01", True) for c in extra)
    flat = " ".join(result.stderr.split())
    assert (f"answers in {pages} pages: {pages - 3} more than" in flat) is (pages > 3)
    assert ("These are charged to the airtime journal now" in flat) is (3 < pages <= 6)
    assert ("Only 3 of these are charged to the airtime journal now" in flat) is (pages > 6)
    assert "cannot be written" not in flat


def test_a_node_stating_hundreds_of_pages_does_not_use_up_the_hour(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    result = ask(_daemon(_reply("DIR 7/999 n=0")), command="directs")

    assert result.exit_code == ExitCode.OK, result.stderr
    _, extra = _journal(env)
    assert extra["relay_seconds"] == pytest.approx(3 * _PAGE, abs=5e-6)
    flat = " ".join(result.stderr.split())
    assert "answers in 999 pages: 996 more than the 3 charged before sending" in flat


def test_a_failed_extra_charge_is_told_once_also_when_interrupted_later(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME
    monkeypatch.setattr(
        "meshprovision.cli.dm_transmit.echo_json", lambda _: _interrupt(signal.SIGINT)
    )

    def _break(_: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        path.write_text("{")
        return _reply("DIR 1/99 n=0")

    result = ask(_daemon(_break), "--json", command="directs")

    assert result.exit_code == ExitCode.INTERRUPTED
    assert " ".join(result.stderr.split()).count("written, so 3 page(s) are missing") == 1


def test_a_page_that_did_not_come_is_charged_too(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    ask(_daemon(_reply("DIR 1/5 n=0")), command="directs")

    assert _journal(env)[1]["relay_seconds"] == pytest.approx(2 * _PAGE, abs=5e-6)


def test_the_extra_charge_joins_what_another_run_wrote_meanwhile(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME
    other = {"time": time.time(), "node_id": "deadbe02", "relay_seconds": 1.0}

    def _meanwhile(_: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        document = json.loads(path.read_text())
        document["charges"].append(other)
        path.write_text(json.dumps(document))
        return _reply("DIR 1/4 n=0")

    ask(_daemon(_meanwhile), command="directs")

    assert [c["node_id"] for c in _journal(env)] == ["deadbe01", "deadbe02", "deadbe01"]


@pytest.mark.parametrize("how", ["write", "lock", "unreadable"])
def test_an_extra_charge_that_cannot_be_written_is_a_warning(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    from meshprovision.cli import dm_transmit

    monkeypatch.setattr(dm_transmit, "_LOCK_SECONDS", 0.1)
    path = Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME

    def _break(_: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        if how == "write":
            monkeypatch.setattr("meshprovision.dm.airtime.write_json", lambda *_, **__: False)
        elif how == "lock":
            monkeypatch.setattr(dm_transmit, "exclusive_lock", _no_lock)
        else:
            path.write_text("{")
        return _reply("DIR 1/4 n=0")

    def _no_lock(*_: Any, **__: Any) -> None:
        raise OSError("no lock")

    result = ask(_daemon(_break), "--json", command="directs")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _document(result)["parts"] == ["DIR 1/4 n=0"]
    assert len(_stored(env)) == 1
    flat = " ".join(result.stderr.split())
    assert "cannot be written, so 1 page(s) are missing from it" in flat
    assert "charged to the airtime journal now" not in flat
    if how == "unreadable":
        assert path.read_text() == "{"  # not replaced by one without the other charges
    else:
        assert len(_journal(env)) == 1


@pytest.mark.parametrize("when", ["waiting", "before the write", "after the write"])
def test_an_interrupt_leaves_exactly_one_extra_charge(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    from meshprovision.dm.ask import Answer

    add, calls = Answer.add, []

    def _add(self: Answer, *args: Any, **kwargs: Any) -> None:
        add(self, *args, **kwargs)
        _interrupt(signal.SIGINT)

    def _write(*args: Any) -> bool:
        calls.append(1)
        if len(calls) == 2 and when == "before the write":
            _interrupt(signal.SIGINT)
        written = airtime.write_journal(*args)
        if len(calls) == 2:
            _interrupt(signal.SIGINT)
        return written

    if when == "waiting":
        monkeypatch.setattr(Answer, "add", _add)
    else:
        monkeypatch.setattr("meshprovision.cli.dm_transmit.write_journal", _write)

    result = ask(_daemon(_reply("DIR 1/4 n=0")), command="directs")

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    assert len(_stored(env)) == 1
    assert [c["relay_seconds"] for c in _journal(env)] == [
        pytest.approx(0.544256, abs=5e-6),
        pytest.approx(_PAGE, abs=5e-6),
    ]


def test_the_wait_announced_for_directs_includes_its_pages(ask: Callable[..., Result]) -> None:
    directs = ask(_all_pages(1), command="directs", before=("-v",))

    flat = " ".join(directs.stderr.split())
    assert "Waiting up to 1 s for the reply, and up to 60 s more for its pages" in flat


@pytest.mark.parametrize(("build", "recorded"), [("rak4631", "no LoRaOTA"), ("", "unknown")])
def test_ota_is_not_sent_to_a_build_without_it(
    ask: Callable[..., Result],
    env: dict[str, str],
    seed_db: Callable[..., Path],
    build: str,
    recorded: str,
) -> None:
    _seed(seed_db, build_env=build)
    daemon = _daemon()

    result = ask(daemon, "--json", command="ota")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _codes(_document(result)) == ["no_lora_ota"]
    assert recorded in _document(result)["refusals"][0]["message"]
    assert daemon.received == []
    assert _journal(env) == []


def _interrupt(signum: signal.Signals) -> None:
    assert signal.getsignal(signum) is not signal.SIG_DFL, "it would end the process"
    os.kill(os.getpid(), signum)


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupt_while_disconnecting_keeps_the_whole_reply(
    ask: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    signum: signal.Signals,
) -> None:
    close = connection.close_interface

    def _close(iface: MeshInterface) -> None:
        assert [d["parts"] for d in _stored(env)] == [["one", "two"]]  # before disconnecting
        close(iface)
        _interrupt(signum)

    monkeypatch.setattr(connection, "close_interface", _close)
    daemon = _daemon(_reply("one"), _reply("two"))

    result = ask(daemon)

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    assert len(_packets(daemon)) == 1
    assert len(_journal(env)) == 1
    assert [d["parts"] for d in _stored(env)] == [["one", "two"]]
    flat = " ".join(result.stderr.split())
    assert "!ver was sent, and stays charged" in flat
    assert flat.count("of the reply is stored as deadbe01-") == 1


def test_an_interrupt_while_printing_is_told_the_same(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "meshprovision.cli.dm_transmit.echo_json", lambda _: _interrupt(signal.SIGTERM)
    )

    result = ask(_daemon(_reply("kept")), "--json")

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    assert [d["parts"] for d in _stored(env)] == [["kept"]]
    assert "!ver was sent, and stays charged" in " ".join(result.stderr.split())


def _come_back_as(daemon: FakeDaemon, node_num: int) -> Callable[[], None]:
    """Return what drops the first link and waits for the library to make it again."""
    links: list[socket.socket] = []
    daemon.afterwards = links.append
    daemon.connections = 2

    def _drop() -> None:
        daemon.node_num = node_num
        links[0].shutdown(socket.SHUT_RDWR)
        limit = time.monotonic() + 5
        while len(links) < 2:
            assert time.monotonic() < limit, "the library did not reconnect"
            threading.Event().wait(0.01)

    return _drop


@pytest.mark.parametrize("node_num", [0xDEADBE77, _GATEWAY])
@pytest.mark.parametrize("step", ["exclusive_lock", "read_journal"])
def test_a_link_made_again_after_the_checks_sends_and_charges_nothing(
    ask: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    step: str,
    node_num: int,
) -> None:
    """``exclusive_lock`` stands for the up to 5 s that waiting for another run takes."""
    from meshprovision.cli import dm_transmit

    daemon = _daemon(_reply("x"))
    drop = _come_back_as(daemon, node_num)
    original = getattr(dm_transmit, step)

    def _slow(*args: Any, **kwargs: Any) -> Any:
        drop()
        return original(*args, **kwargs)

    monkeypatch.setattr(dm_transmit, step, _slow)

    result = ask(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []
    assert _journal(env) == []
    assert result.stdout == ""
    flat = " ".join(result.stderr.split())
    assert "nothing was sent, and nothing was charged" in flat


def test_a_link_made_again_after_the_charge_sends_nothing_and_keeps_the_charge(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = _daemon(_reply("x"))
    drop = _come_back_as(daemon, 0xDEADBE77)

    def _write(*args: Any) -> bool:
        written = airtime.write_journal(*args)
        drop()
        return written

    monkeypatch.setattr("meshprovision.cli.dm_transmit.write_journal", _write)

    result = ask(daemon)

    assert result.exit_code == ExitCode.PROVISIONING
    assert _packets(daemon) == []
    assert len(_journal(env)) == 1
    flat = " ".join(result.stderr.split())
    assert "nothing was sent, but the command stays charged" in flat


def test_an_interrupt_before_the_charge_speaks_of_no_charge(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "meshprovision.cli.dm_transmit.live_findings", lambda *_, **__: _interrupt(signal.SIGINT)
    )
    daemon = _daemon()

    result = ask(daemon)

    assert result.exit_code == ExitCode.INTERRUPTED
    assert (_packets(daemon), _journal(env)) == ([], [])
    assert "!ver" not in result.stderr


@pytest.mark.parametrize("when", ["writing", "charged"])
def test_an_interrupt_between_the_charge_and_the_send_says_both(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    def _write(*args: Any) -> bool:
        assert airtime.write_journal(*args)
        _interrupt(signal.SIGINT)
        return True

    def _take(_: PacketLog, **__: float) -> None:
        _interrupt(signal.SIGINT)

    if when == "writing":
        monkeypatch.setattr("meshprovision.cli.dm_transmit.write_journal", _write)
    else:
        monkeypatch.setattr(PacketLog, "take", _take)
    daemon = _daemon()

    result = ask(daemon)

    assert result.exit_code == ExitCode.INTERRUPTED
    assert _packets(daemon) == []
    assert len(_journal(env)) == 1
    said = {
        "writing": "!ver was not sent, but may already be charged to the airtime journal",
        "charged": "!ver was not sent, but stays charged to the airtime journal",
    }
    assert said[when] in " ".join(result.stderr.split())


def test_without_a_lock_between_processes_it_does_not_send(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.db.locking.fcntl", None)
    daemon = _daemon()

    result = ask(daemon)
    argv = ["dm", "ask", "deadbe01", "ver", "--gateway", "deadbe0a", "--dry-run"]
    planned = invoke(CliRunner(), argv, env)

    assert planned.exit_code == ExitCode.OK, planned.stderr
    assert result.exit_code == ExitCode.CONFIG
    assert "not available on this system" in " ".join(result.stderr.split())
    assert daemon.received == []
    assert _journal(env) == []


def test_a_packet_delivered_twice_is_one_part(ask: Callable[..., Result]) -> None:
    result = ask(
        _daemon(_reply("one", packet_id=70), _reply("one", packet_id=70), _reply("two")), "--json"
    )

    assert _document(result)["parts"] == ["one", "two"]
    assert "Ignored text(s) from !deadbe01: 1 delivered again" in " ".join(result.stderr.split())


def test_an_interrupt_while_storing_still_stores(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from meshprovision.dm.store import ReplyStore

    add = ReplyStore.add
    calls: list[int] = []

    def _add(self: ReplyStore, *args: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            _interrupt(signal.SIGINT)
        return add(self, *args)

    monkeypatch.setattr(ReplyStore, "add", _add)

    result = ask(_daemon(_reply("kept")))

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    assert [d["parts"] for d in _stored(env)] == [["kept"]]


def test_an_interrupt_after_a_failed_journal_write_speaks_of_no_charge(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    close = connection.close_interface
    monkeypatch.setattr("meshprovision.dm.airtime.write_json", lambda *_, **__: False)
    monkeypatch.setattr(
        connection, "close_interface", lambda iface: (close(iface), _interrupt(signal.SIGINT))
    )

    result = ask(_daemon())

    assert result.exit_code == ExitCode.INTERRUPTED
    assert _journal(env) == []
    assert "charged" not in result.stderr


def test_a_reply_over_a_link_made_again_brings_no_warning(
    ask: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    from meshprovision.dm.ask import Answer

    daemon = _daemon(_reply("kept"))
    drop = _come_back_as(daemon, _GATEWAY)
    add = Answer.add

    def _add(self: Answer, *args: Any, **kwargs: Any) -> None:
        add(self, *args, **kwargs)
        drop()

    monkeypatch.setattr(Answer, "add", _add)

    result = ask(daemon)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "made again" not in result.stderr

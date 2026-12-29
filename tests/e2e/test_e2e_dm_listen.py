"""``mesh dm listen``: the real library over a socket pair, against a daemon that records.

Every method of the library that leads to a mesh packet raises in all of these tests.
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
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn

import pytest
from meshtastic.mesh_interface import MeshInterface
from meshtastic.node import Node
from meshtastic.protobuf import mesh_pb2, portnums_pb2

from meshprovision.cli import dm_listen
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ref_for
from meshprovision.dm.seeds import read_seeds, write_seeds
from meshprovision.errors import ExitCode
from meshprovision.remote.plan_types import SeedNote
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon, text_packet
from tests.hint_lines import next_block, next_commands
from tests.library_sends import mesh_senders

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_REPLIES = Path(__file__).parents[1] / "unit" / "dm_replies"
_FRIEND = 0xDEADBE02
_STRANGER = 0xDEADBE99
_BROADCAST = 0xFFFFFFFF


def _parts(name: str) -> list[str]:
    parts: list[str] = json.loads((_REPLIES / f"{name}.json").read_text(encoding="utf-8"))["parts"]
    return parts


def _drop(conn: socket.socket) -> None:
    """End the connection, once the client has read all and sent its keepalive."""
    threading.Event().wait(0.3)
    conn.shutdown(socket.SHUT_RDWR)


@pytest.fixture(autouse=True)
def send_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make whatever leads to a mesh packet raise, and record the call."""
    calls: list[str] = []

    def _refuse(name: str) -> Callable[..., NoReturn]:
        def _raise(*_: object, **__: object) -> NoReturn:
            calls.append(name)
            raise AssertionError(f"{name} was called")

        return _raise

    patched = set()
    for cls in (MeshInterface, Node):
        for name in mesh_senders() & set(vars(cls)):
            monkeypatch.setattr(cls, name, _refuse(name))
            patched.add(name)
    assert {"_sendPacket", "sendData", "sendText", "_sendAdmin", "requestConfig"} <= patched
    return calls


@pytest.fixture
def database(seed_db: Callable[..., Path]) -> Path:
    return seed_db(nodes=[NodeRecord(node_id="deadbe01"), NodeRecord(node_id="deadbe02")])


@pytest.fixture
def listen(
    runner: CliRunner,
    env: dict[str, str],
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
    send_calls: list[str],
) -> Callable[..., Result]:
    def _run(daemon: FakeDaemon, *options: str, before: tuple[str, ...] = ()) -> Result:
        daemon.install(monkeypatch)
        fingerprint = db_fingerprint(database)
        argv = [*before, "dm", "listen", "--gateway", "deadbe0a", "--host", "192.0.2.1"]
        result = invoke(runner, [*argv, *(options or ("--for", "1s"))], env)
        assert send_calls == []
        assert set(daemon.sent()) <= {"want_config_id", "heartbeat", "disconnect"}
        # A heartbeat with nonce 1 makes the firmware broadcast its node info.
        assert {m.heartbeat.nonce for m in daemon.received} <= {0}
        assert db_fingerprint(database) == fingerprint
        assert result.stdout == ""
        return result

    return _run


def _stored(env: dict[str, str]) -> list[dict[str, Any]]:
    directory = Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies"
    return [json.loads(path.read_text()) for path in sorted(directory.glob("*.json"))]


def test_replies_are_stored_and_the_client_sends_only_link_messages(
    listen: Callable[..., Result], env: dict[str, str], runner: CliRunner
) -> None:
    pages = _parts("directs-1")
    daemon = FakeDaemon(
        packets=lambda: [
            text_packet(pages[0]),
            text_packet("who is this?", sender=_FRIEND),
            *(text_packet(page) for page in pages[1:]),
        ]
    )

    result = listen(daemon)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert daemon.sent()[:2] == ["want_config_id", "heartbeat"]
    assert [(d["node_id"], d["command"], d["parser"], d["parts"]) for d in _stored(env)] == [
        ("deadbe01", None, "directs/1", pages),
        ("deadbe02", None, None, ["who is this?"]),
    ]
    assert re.search(
        r"!deadbe01: directs/1, 2 message\(s\), .* UTC, stored as deadbe01-", result.stderr
    )
    assert "!deadbe02: format not known, 1 message(s)" in result.stderr
    assert "Stored 2 reply(s). Ignored no packet." in result.stderr
    assert "made again" not in result.stderr

    shown = invoke(runner, ["dm", "show", "deadbe01"], env)
    as_json = invoke(runner, ["dm", "show", "deadbe01", "--json"], env)
    assert "(unsolicited)" in shown.stderr
    [reply] = json.loads(as_json.stdout)["replies"]
    assert reply["command"] is None
    assert reply["parsed"]["fields"]["complete"] is True


def test_an_unsolicited_reply_can_be_made_a_fixture(
    listen: Callable[..., Result], env: dict[str, str], runner: CliRunner, tmp_path: Path
) -> None:
    listen(FakeDaemon(packets=lambda: [text_packet(part) for part in _parts("ver-1")]))
    [path] = (Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies").glob("*.json")
    out = tmp_path / "fixture.json"

    result = invoke(runner, ["dm", "fixture", path.stem, "--out", str(out)], env)

    assert result.exit_code == ExitCode.OK, result.stderr
    document = json.loads(out.read_text())
    assert (document["command"], document["parser"]) == (None, "ver/1")


def test_every_other_packet_is_counted_by_reason_and_named_with_verbose(
    listen: Callable[..., Result], env: dict[str, str]
) -> None:
    undecoded = mesh_pb2.MeshPacket(to=_BROADCAST, encrypted=b"hidden")
    setattr(undecoded, "from", _STRANGER)
    daemon = FakeDaemon(
        packets=lambda: [
            undecoded,
            text_packet(b"position-bytes", port=portnums_pb2.PortNum.POSITION_APP, to=_BROADCAST),
            text_packet("channel-chat", pki=False, to=_BROADCAST),
            text_packet("for-someone-else", to=_FRIEND),
            text_packet("from-a-stranger", sender=_STRANGER),
            text_packet("queued-yesterday", age=86_400),
            text_packet("clock-not-set", age=None),
        ]
    )

    result = listen(daemon, "--for", "1s", before=("-v",))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _stored(env) == []
    assert (
        "Stored 0 reply(s). Ignored 7 packet(s): 2 not text, 1 not PKI-encrypted, "
        "1 not to the gateway, 1 not from a database node, 1 received before listening began, "
        "1 without a receive time."
    ) in result.stderr
    lines = [line for line in result.stderr.splitlines() if "ignored a packet" in line]
    assert len(lines) == 7
    assert "!deadbe99" in lines[0]
    assert re.search(r"received before listening began.*8640\ds before", lines[5])
    for text in (
        "position",
        "chat",
        "someone-else",
        "stranger",
        "yesterday",
        "clock-not",
        "hidden",
    ):
        assert text not in result.stderr


def test_without_verbose_an_ignored_packet_is_only_counted(listen: Callable[..., Result]) -> None:
    result = listen(FakeDaemon(packets=lambda: [text_packet("chat", pki=False)]))

    assert "ignored a packet" not in result.stderr
    assert "1 not PKI-encrypted" in result.stderr


def test_a_reply_is_closed_and_stored_when_the_node_is_quiet(
    listen: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.dm.listen.QUIET_SECONDS", 0.3)

    def _later(conn: socket.socket) -> None:
        threading.Event().wait(1.2)
        data = mesh_pb2.FromRadio(packet=text_packet("second")).SerializeToString()
        conn.sendall(b"\x94\xc3" + len(data).to_bytes(2, "big") + data)

    daemon = FakeDaemon(packets=lambda: [text_packet("first")], afterwards=_later)
    result = listen(daemon, "--for", "3s")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert sorted(d["parts"][0] for d in _stored(env)) == ["first", "second"]


def test_control_characters_and_bytes_that_are_no_utf8_are_kept_but_not_printed(
    listen: Callable[..., Result], env: dict[str, str]
) -> None:
    result = listen(FakeDaemon(packets=lambda: [text_packet(b"\x1b[2J\xff")]))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _stored(env)[0]["parts"] == ["\x1b[2J\udcff"]
    assert "\x1b" not in result.stderr


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupt_keeps_what_was_received(
    listen: Callable[..., Result],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    signum: signal.Signals,
) -> None:
    listening = threading.Event()
    run = dm_listen._Listener.run

    def _run(*args: Any) -> None:
        listening.set()
        try:
            run(*args)
        finally:
            listening.clear()

    def _kill(_: socket.socket) -> None:
        # Only while the command listens: at any other time it would end pytest.
        if listening.wait(5):
            threading.Event().wait(0.3)
            if listening.is_set():
                os.kill(os.getpid(), signum)

    monkeypatch.setattr(dm_listen._Listener, "run", _run)
    daemon = FakeDaemon(packets=lambda: [text_packet("half a reply")], afterwards=_kill)
    result = listen(daemon, "--for", "30s")

    assert result.exit_code == ExitCode.INTERRUPTED, result.stderr
    assert [d["parts"] for d in _stored(env)] == [["half a reply"]]
    assert "Stored 1 reply(s)." in result.stderr
    assert "Interrupted" in result.stderr


def test_another_node_than_the_gateway_is_refused(
    listen: Callable[..., Result], env: dict[str, str]
) -> None:
    result = listen(FakeDaemon(node_num=_FRIEND, packets=lambda: [text_packet("x", to=_FRIEND)]))

    assert result.exit_code == ExitCode.PROVISIONING
    assert "!deadbe02" in result.stderr
    assert "!deadbe0a" in result.stderr
    assert _stored(env) == []


def test_no_connection_is_the_usual_connection_error(listen: Callable[..., Result]) -> None:
    result = listen(FakeDaemon(connections=0))

    assert result.exit_code == ExitCode.PROVISIONING
    assert "Failed to connect over TCP" in result.stderr


def test_a_lost_connection_ends_the_run_and_keeps_what_was_received(
    listen: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dm_listen, "LOST_AFTER_SECONDS", 0.2)
    daemon = FakeDaemon(
        packets=lambda: [text_packet("kept")],
        afterwards=_drop,
    )

    result = listen(daemon, "--for", "30s")

    assert result.exit_code == ExitCode.PROVISIONING, result.stderr
    assert "connection to the gateway was lost" in result.stderr
    assert [d["parts"] for d in _stored(env)] == [["kept"]]


def test_a_connection_the_library_restores_is_listened_to_again(
    listen: Callable[..., Result], env: dict[str, str]
) -> None:
    drops = iter([True, False])

    def _drop_once(conn: socket.socket) -> None:
        if next(drops):
            _drop(conn)

    daemon = FakeDaemon(packets=lambda: [text_packet("text")], afterwards=_drop_once, connections=2)
    result = listen(daemon)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert [d["parts"] for d in _stored(env)] == [["text", "text"]]
    assert "was made again 1 time(s)" in result.stderr


def test_a_reply_that_cannot_be_stored_fails_the_run(
    listen: Callable[..., Result], env: dict[str, str]
) -> None:
    replies = Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies"
    replies.parent.mkdir(parents=True, mode=0o700)
    replies.write_text("in the way")

    result = listen(FakeDaemon(packets=lambda: [text_packet("text")]))

    assert result.exit_code == ExitCode.DATASOURCE
    assert "could not be stored" in result.stderr


@pytest.mark.parametrize("value", ["0m", "61m", "2h", "3601s", "10", "1.5m", "-1m", "", "m"])
def test_a_duration_that_is_none_or_too_long_is_refused_before_connecting(
    listen: Callable[..., Result], value: str
) -> None:
    daemon = FakeDaemon(node_num=_FRIEND)  # if it did connect, it would not listen for long

    result = listen(daemon, f"--for={value}")

    assert result.exit_code == ExitCode.CONFIG
    assert "--for" in result.stderr
    assert daemon.received == []


def test_the_gateway_is_required(runner: CliRunner, env: dict[str, str]) -> None:
    result = invoke(runner, ["dm", "listen", "--host", "192.0.2.1"], env)

    assert result.exit_code == ExitCode.CONFIG
    assert "--gateway" in result.stderr


def test_a_cache_directory_others_can_write_is_refused_before_connecting(
    listen: Callable[..., Result], env: dict[str, str]
) -> None:
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o777)
    daemon = FakeDaemon()

    result = listen(daemon)

    assert result.exit_code == ExitCode.CONFIG
    assert daemon.received == []


@pytest.mark.parametrize(
    ("options", "seconds"),
    [(("--timeout", "300"), 600), (("--for", "60m"), 3600), (("--for", "90s"), 90)],
    ids=["default", "longest", "seconds"],
)
def test_how_long_it_listens(
    listen: Callable[..., Result],
    monkeypatch: pytest.MonkeyPatch,
    options: tuple[str, ...],
    seconds: int,
) -> None:
    ran: list[float] = []
    monkeypatch.setattr(dm_listen._Listener, "run", lambda *args: ran.append(args[-1]))

    result = listen(FakeDaemon(), *options)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert ran == [seconds]


def test_a_link_that_keeps_dropping_is_reported_although_the_run_ends_well(
    listen: Callable[..., Result],
) -> None:
    """As when another program and mesh take the gateway's one connection in turns."""
    daemon = FakeDaemon(afterwards=_drop, connections=100)

    result = listen(daemon, "--for", "2s")

    assert result.exit_code == ExitCode.OK, result.stderr
    found = re.search(r"connection to the gateway was made again (\d+) time", result.stderr)
    assert found is not None, result.stderr
    assert int(found[1]) >= 2
    assert "another program" in result.stderr
    assert "replies may be missing" in result.stderr


def test_a_packet_without_a_sender_is_counted_and_its_text_never_printed(
    listen: Callable[..., Result],
) -> None:
    """The library would print it whole, on STDOUT."""
    result = listen(
        FakeDaemon(packets=lambda: [text_packet("hush", sender=0)]), "--for", "1s", before=("-vv",)
    )

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "hush" not in result.stdout + result.stderr
    assert "1 not from a database node" in result.stderr


def test_packets_that_did_not_fit_are_said_to_be_missing(
    listen: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.provisioning.fromradio_capture.PacketLog.dropped", 3)

    result = listen(FakeDaemon())

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "3 packet(s) came faster than they could be read" in result.stderr


def test_a_closed_stderr_fails_the_run_after_storing(
    listen: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.cli.common.CliContext.stderr_closed", True)

    result = listen(FakeDaemon(packets=lambda: [text_packet("text")]))

    assert result.exit_code == ExitCode.ERROR
    assert [d["parts"] for d in _stored(env)] == [["text"]]


def test_listening_in_vain_says_why_and_repeats_the_command(
    listen: Callable[..., Result],
) -> None:
    silent = listen(FakeDaemon())
    ignored = listen(FakeDaemon(packets=lambda: [text_packet("hush", sender=0xDEADBE77)]))
    came = listen(FakeDaemon(packets=lambda: [text_packet(part) for part in _parts("ver-1")]))

    words = "dm listen --gateway deadbe0a --host 192.0.2.1 --for 1s"
    assert next_commands(silent.stderr) == [f"mesh {words}"]
    assert "Nothing came in" in next_block(silent.stderr)
    assert next_commands(ignored.stderr) == [f"mesh -v {words}"]
    assert next_commands(came.stderr) == ["mesh dm show deadbe01"]


def test_a_verbose_run_is_not_told_to_be_verbose(listen: Callable[..., Result]) -> None:
    hush = FakeDaemon(packets=lambda: [text_packet("hush", sender=0xDEADBE77)])

    result = listen(hush, "--for", "1s", before=("-v",))

    words = "dm listen --gateway deadbe0a --host 192.0.2.1 --for 1s"
    assert next_commands(result.stderr) == [f"mesh {words}"]
    assert "this time" not in next_block(result.stderr)


@pytest.mark.parametrize(
    ("state", "first"),
    [
        ("verified", "mesh dm ask deadbe02 ota --gateway deadbe0a --dry-run"),
        ("timeout", "mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --dry-run"),
    ],
)
def test_the_result_of_a_transfer_is_stored_ends_its_note_and_leads_on(
    listen: Callable[..., Result], env: dict[str, str], state: str, first: str
) -> None:
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    note = SeedNote("!deadbe01", "!deadbe02", time.time() - 7200, "2.8.4.2612262108", True)
    assert write_seeds(cache, (note,))
    text = f"OTA seed !deadbe02 {state} 277/277"

    result = listen(FakeDaemon(packets=lambda: [text_packet(text)]))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "seed-result/1" in result.stderr
    assert f"transfer to !deadbe02 ended: {state}, 277 of 277 parts" in result.stderr
    assert next_commands(result.stderr)[0] == first
    assert next_commands(result.stderr)[-1] == "mesh dm show deadbe01"
    [stored] = _stored(env)
    assert (stored["command"], stored["parts"]) == (None, [text])
    [after] = read_seeds(cache) or ()
    assert after.state == state


@pytest.mark.parametrize(("sent_with", "counts"), [(b"k" * 32, True), (b"x" * 32, False)])
def test_a_result_under_another_key_than_the_recorded_one_ends_nothing(
    listen: Callable[..., Result],
    env: dict[str, str],
    seed_db: Callable[..., Path],
    sent_with: bytes,
    counts: bool,
) -> None:
    key = KeyRecord(
        key_ref=ref_for("deadbe01", KeyType.ADMIN_PUBLIC),
        owner_node_id="deadbe01",
        key_type=KeyType.ADMIN_PUBLIC,
        key_value=base64.b64encode(b"k" * 32).decode("ascii"),
    )
    seed_db(
        nodes=[NodeRecord(node_id="deadbe01"), NodeRecord(node_id="deadbe02")],
        keys=[key],
    )
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    note = SeedNote("!deadbe01", "!deadbe02", time.time() - 7200, "2.8.4.2612262108", True)
    assert write_seeds(cache, (note,))
    text = "OTA seed !deadbe02 verified 277/277"

    result = listen(FakeDaemon(packets=lambda: [text_packet(text, key=sent_with)]))

    assert result.exit_code == ExitCode.OK, result.stderr
    [after] = read_seeds(cache) or ()
    assert (after.state == "verified", "ended: verified" in result.stderr) == (counts, counts)
    assert ("encrypted with another key" in result.stderr) is not counts
    assert len(_stored(env)) == counts


def test_a_receiving_gateway_is_not_to_be_asked_through_itself(
    listen: Callable[..., Result],
) -> None:
    text = "OTA seed !deadbe0a verified 277/277"

    result = listen(FakeDaemon(packets=lambda: [text_packet(text)]))

    assert next_commands(result.stderr)[0] == (
        "mesh dm ask deadbe0a ota --gateway <GATEWAY> --dry-run"
    )

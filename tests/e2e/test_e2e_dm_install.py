"""``mesh dm install``: against the fake daemon of ``ask``. It would reboot a real node.

As for ``seed``, only ``isatty`` is a stand-in: the question, the comparison and the refusals
are the real ones, and what was sent is read off the link.
"""

from __future__ import annotations

import signal
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import _NamedTextIOWrapper
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import mesh_pb2

from meshprovision.cli.common import CliContext
from meshprovision.dm import airtime
from meshprovision.dm.installs import INSTALLS_FILENAME, read_installs, write_installs
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import ExitCode
from meshprovision.nodeid import NodeId
from meshprovision.provisioning import connection
from meshprovision.provisioning.fromradio_capture import PacketLog
from meshprovision.remote.plan_types import InstallNote
from tests.e2e.conftest import invoke
from tests.e2e.test_e2e_dm_seed import _cache, _flat, nodes, run, seed_nodes, terminal
from tests.e2e.test_e2e_dm_transmit import (
    _GATEWAY,
    _TARGET_KEY,
    _codes,
    _daemon,
    _document,
    _interrupt,
    _journal,
    _packets,
    _reply,
    _routing,
    _settings,
    _short_waits,
    _stored,
)

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

    from tests.e2e.fake_daemon import FakeDaemon

pytestmark = pytest.mark.e2e

__all__ = ["_short_waits", "nodes", "run", "seed_nodes", "terminal"]  # fixtures

_OK = "OK installing, rebooting in a few seconds"
_READY = (
    "OTA ready 2.8.4.2612281054 277/277 seed\nnode ready\n"
    "resumes: seed 0 (nodeinfo 0), rx 1; keys restored 0\n!seed duty 2.0%"
)
_INSTALLED = "OTA installed 2.8.4.2612281054 277/277 seed\n!seed duty 2.0%"

Install = Callable[..., "Result"]


def _told(env: dict[str, str], text: str = _READY, *, minutes: float = 2) -> None:
    """NODE answered ``!ota`` with ``text`` so long ago."""
    clock = datetime.fromtimestamp(time.time() - minutes * 60, tz=UTC)
    store = ReplyStore(_cache(env) / REPLIES_DIRNAME, clock=lambda: clock)
    store.add(NodeId.from_hex("deadbe01"), DmCommand.OTA, [text])


@pytest.fixture
def install(run: Callable[..., Result]) -> Install:
    def _install(daemon: FakeDaemon, *options: str, **kwargs: Any) -> Result:
        return run(
            daemon, *options, **{"command": ("install", "deadbe01"), "typed": "EX01\n", **kwargs}
        )

    return _install


def _assert_nothing_happened(daemon: FakeDaemon, env: dict[str, str]) -> None:
    assert daemon.received == []
    assert _journal(env) == []
    assert read_installs(_cache(env)) == ()


@pytest.mark.usefixtures("terminal")
def test_the_typed_name_sends_exactly_one_command(install: Install, env: dict[str, str]) -> None:
    _told(env)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    [packet] = _packets(daemon)
    assert (packet.to, packet.decoded.payload) == (0xDEADBE01, b"!install")
    assert (packet.want_ack, packet.pki_encrypted, packet.public_key) == (True, True, _TARGET_KEY)
    document = _document(result)
    assert (document["command"], document["outcome"], document["result"]) == (
        "install",
        "reply",
        "ok",
    )
    assert document["parts"] == [_OK]
    assert "seed_target" not in document
    assert [(s["command"], s["parts"]) for s in _stored(env)][-1] == ("install", [_OK])
    assert [charge["node_id"] for charge in _journal(env)] == ["deadbe01"]
    [note] = read_installs(_cache(env)) or ()
    assert note.node == "!deadbe01"
    assert abs(note.asked_at - time.time()) < 60


@pytest.mark.usefixtures("terminal")
def test_what_to_do_next_is_told_and_success_is_not_claimed(
    install: Install, env: dict[str, str]
) -> None:
    _told(env)
    daemon = _daemon(_reply(_OK))

    said = _flat(install(daemon))

    assert "about a minute" in said
    ask = "mesh dm ask deadbe01 ver --gateway deadbe0a --host 192.0.2.1 --transmit"
    assert ask in said
    assert said.count("mesh dm ask deadbe01 ver") == 1
    assert "to install and reboot" in said
    assert "does not see whether" in said
    assert len(_packets(daemon)) == 1
    assert len(daemon._threads) == 1  # it did not connect again


@pytest.mark.usefixtures("terminal")
def test_the_question_shows_the_whole_reply_its_age_and_the_risk(
    install: Install, env: dict[str, str]
) -> None:
    _told(env, _READY + "\nodd\x1b[2J line", minutes=12)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, typed="no\n")

    said = _flat(result)
    for line in (*_READY.split("\n"), "odd", "line"):
        assert line in said
    for phrase in (
        "Its last answer to !ota, stored 12 min ago (",
        "UTC",
        "reboots",
        "about a minute",
        "site visit",
        "USB",
        "exception",
        "EX01",
        "!deadbe01",
    ):
        assert phrase in said
    assert "\x1b" not in result.stderr
    assert result.stdout == ""
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(
    "typed",
    ["ex01\n", "EX0\n", "EX01 \n", "GW0A\n", "y\n", "yes\n", "\n", "!deadbe01\n", "no\nEX01\n", ""],
)
def test_anything_but_the_exact_name_sends_nothing(
    install: Install, env: dict[str, str], typed: str
) -> None:
    """The last one is the end of the input (Ctrl-D)."""
    _told(env)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, typed=typed)

    assert result.exit_code == ExitCode.INTERRUPTED
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("option", ["--yes", "-y"])
def test_there_is_no_yes_option(install: Install, env: dict[str, str], option: str) -> None:
    _told(env)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, option)

    assert result.exit_code == ExitCode.CONFIG
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
def test_assuming_yes_does_not_answer_it(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    build = CliContext.build
    monkeypatch.setattr(CliContext, "build", lambda **kw: build(**kw).with_assume_yes(True))
    _told(env)
    daemon = _daemon(_reply(_OK))

    assert install(daemon, typed="\n").exit_code == ExitCode.INTERRUPTED
    _assert_nothing_happened(daemon, env)


@pytest.mark.parametrize("before", [(), ("--interactive",), ("--non-interactive",)])
def test_a_piped_answer_is_refused(
    install: Install, env: dict[str, str], before: tuple[str, ...]
) -> None:
    for name in ("YES", "ASSUME_YES", "CONFIRM"):
        env[f"MESHPROVISION_{name}"] = env[name] = "EX01"
    _told(env)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, before=before)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "terminal" in _flat(result)
    _assert_nothing_happened(daemon, env)


@pytest.mark.parametrize("piped", ["<stdin>", "<stderr>"])
def test_both_the_question_and_the_answer_need_the_terminal(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, piped: str
) -> None:
    monkeypatch.setattr(
        _NamedTextIOWrapper, "isatty", lambda self: self.name != piped, raising=False
    )
    _told(env)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, before=("--interactive",))

    assert result.exit_code == ExitCode.PROVISIONING
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(
    ("text", "minutes", "code"),
    [
        (None, 0, "no_fresh_ota_reply"),
        (_READY, 61, "no_fresh_ota_reply"),
        (_INSTALLED, 2, "not_ready_to_install"),
        (_READY.replace("277/277", "276/277"), 2, "not_ready_to_install"),
        ("something new", 2, "not_ready_to_install"),
    ],
)
def test_an_offline_refusal_neither_asks_nor_connects(
    install: Install, env: dict[str, str], text: str | None, minutes: float, code: str
) -> None:
    if text is not None:
        _told(env, text, minutes=minutes)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    document = _document(result)
    assert _codes(document) == [code]
    assert (document["sent"], document["outcome"], document["result"]) == (False, "not_sent", None)
    ask = "`mesh dm ask deadbe01 ota --gateway deadbe0a --transmit`"
    assert ask in document["refusals"][0]["message"]
    assert "Type " not in result.stderr
    _assert_nothing_happened(daemon, env)


@pytest.mark.parametrize(("text", "code"), [(_READY, ExitCode.OK), (None, ExitCode.PROVISIONING)])
def test_a_dry_run_asks_nothing_and_writes_nothing(
    install: Install, env: dict[str, str], text: str | None, code: ExitCode
) -> None:
    if text is not None:
        _told(env, text)
    daemon = _daemon()

    result = install(daemon, mode="--dry-run", typed=None)

    assert result.exit_code == code, result.stderr
    assert "!install to !deadbe01" in result.stdout
    assert ("reboots" in result.stdout) is (text is not None)
    _assert_nothing_happened(daemon, env)


def test_a_mode_is_needed(install: Install, env: dict[str, str]) -> None:
    result = install(_daemon(), mode=None, typed=None)

    assert result.exit_code == ExitCode.CONFIG
    assert "mesh dm install needs --dry-run or --transmit" in _flat(result)


@pytest.mark.usefixtures("terminal")
def test_a_second_install_within_ten_minutes_is_refused(
    install: Install, env: dict[str, str]
) -> None:
    _told(env)
    note = InstallNote("!deadbe01", time.time() - 9 * 60)
    write_installs(_cache(env), (note,))
    daemon = _daemon(_reply(_OK))

    result = install(daemon, "--json")

    assert _codes(_document(result)) == ["install_recent"]
    assert daemon.received == []
    assert read_installs(_cache(env)) == (note,)


@pytest.mark.usefixtures("terminal")
def test_the_answer_an_install_relied_on_does_not_allow_a_second_one(
    install: Install, env: dict[str, str]
) -> None:
    _told(env, minutes=40)
    note = InstallNote("!deadbe01", time.time() - 11 * 60)
    write_installs(_cache(env), (note,))
    daemon = _daemon(_reply(_OK))

    result = install(daemon, "--json")

    assert _codes(_document(result)) == ["no_fresh_ota_reply"]
    assert (daemon.received, read_installs(_cache(env))) == ([], (note,))
    _told(env, minutes=2)
    assert install(_daemon(_reply(_OK))).exit_code == ExitCode.OK


@pytest.mark.usefixtures("terminal")
def test_ten_minutes_later_and_for_another_node_it_goes_on(
    install: Install, env: dict[str, str]
) -> None:
    _told(env)
    other = InstallNote("!deadbe02", time.time())
    write_installs(_cache(env), (InstallNote("!deadbe01", time.time() - 11 * 60), other))

    result = install(_daemon(_reply(_OK)))

    assert result.exit_code == ExitCode.OK, result.stderr
    kept, new = read_installs(_cache(env)) or ()
    assert (kept, new.node) == (other, "!deadbe01")


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("answers", [("OK",), ("OK installing failed",), ("NO copy",), ()])
def test_any_other_answer_claims_nothing_and_keeps_the_note(
    install: Install, env: dict[str, str], answers: tuple[str, ...]
) -> None:
    _told(env)

    result = install(_daemon(*map(_reply, answers)), "--json")

    assert result.exit_code == (ExitCode.OK if answers else ExitCode.PROVISIONING)
    assert _document(result)["result"] == ("unknown" if answers else None)
    assert "is not known" in _flat(result)
    assert "`mesh dm ask deadbe01 ver" in _flat(result)
    assert len(read_installs(_cache(env)) or ()) == 1


@pytest.mark.usefixtures("terminal")
def test_a_command_the_gateway_did_not_send_brings_the_earlier_note_back(
    install: Install, env: dict[str, str]
) -> None:
    """Else an answer from before that install would count again."""
    _told(env)
    other = InstallNote("!deadbe02", time.time() - 60)
    before = InstallNote("!deadbe01", time.time() - 3000)
    write_installs(_cache(env), (before, other))
    refused = mesh_pb2.Routing.Error.PKI_FAILED

    result = install(_daemon(lambda packet: _routing(packet, refused, sender=_GATEWAY)))

    assert result.exit_code == ExitCode.PROVISIONING
    assert "did not send !install" in _flat(result)
    assert "is not known" not in _flat(result)
    assert len(_journal(env)) == 1
    assert read_installs(_cache(env)) == (other, before)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("name", ["write_installs", "read_installs"])
def test_without_a_note_nothing_is_sent_or_charged(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    _told(env)
    failed = False if name == "write_installs" else None
    monkeypatch.setattr(f"meshprovision.cli.dm_install_log.{name}", lambda *_: failed)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, "--json")

    assert _codes(_document(result)) == ["journal_not_written"]
    assert "installs.json" in _document(result)["refusals"][0]["message"]
    assert (_packets(daemon), _journal(env)) == ([], [])


@pytest.mark.usefixtures("terminal")
def test_without_a_charge_nothing_is_sent_and_the_note_is_taken_back(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _told(env)
    monkeypatch.setattr("meshprovision.cli.dm_transmit.write_journal", lambda *_: False)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, "--json")

    assert _codes(_document(result)) == ["journal_not_written"]
    assert (_packets(daemon), read_installs(_cache(env))) == ([], ())


@pytest.mark.usefixtures("terminal")
def test_a_live_refusal_leaves_no_note(install: Install, env: dict[str, str]) -> None:
    _told(env)
    daemon = _daemon(settings=_settings(target_key=None))

    result = install(daemon, "--json")

    assert _codes(_document(result)) == ["target_unknown_to_gateway"]
    assert (_packets(daemon), _journal(env), read_installs(_cache(env))) == ([], [], ())


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("text", [_INSTALLED, _READY.replace("2612281054", "2612291054")])
def test_a_reply_that_came_after_the_question_was_answered_stops_it(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """The person confirmed the one shown."""
    from meshprovision.cli import dm_transmit

    original = dm_transmit.live_findings

    def _meanwhile(*args: Any, **kwargs: Any) -> Any:
        _told(env, text, minutes=0)
        return original(*args, **kwargs)

    monkeypatch.setattr(dm_transmit, "live_findings", _meanwhile)
    _told(env)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, "--json")

    assert _codes(_document(result)) == ["no_fresh_ota_reply"]
    assert (_packets(daemon), _journal(env)) == ([], [])


@pytest.mark.usefixtures("terminal")
def test_an_install_another_run_noted_while_connecting_counts(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from meshprovision.cli import dm_transmit

    original = dm_transmit.live_findings

    def _meanwhile(*args: Any, **kwargs: Any) -> Any:
        write_installs(_cache(env), (InstallNote("!deadbe01", time.time()),))
        return original(*args, **kwargs)

    monkeypatch.setattr(dm_transmit, "live_findings", _meanwhile)
    _told(env)
    daemon = _daemon(_reply(_OK))

    result = install(daemon, "--json")

    assert _codes(_document(result)) == ["no_fresh_ota_reply", "install_recent"]
    assert _packets(daemon) == []


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("when", ["writing", "waiting"])
def test_an_interrupt_keeps_the_note_only_when_the_command_may_be_out(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    _told(env)
    take = PacketLog.take
    daemon = _daemon()

    def _write(*args: Any) -> bool:
        assert airtime.write_journal(*args)
        _interrupt(signal.SIGINT)
        return True

    def _take(self: PacketLog, *, timeout: float) -> Any:
        if timeout > 0:
            _interrupt(signal.SIGINT)
        return take(self, timeout=timeout)

    if when == "writing":
        monkeypatch.setattr("meshprovision.cli.dm_transmit.write_journal", _write)
    else:
        monkeypatch.setattr(PacketLog, "take", _take)

    result = install(daemon)

    assert result.exit_code == ExitCode.INTERRUPTED
    sent = when == "waiting"
    assert len(_packets(daemon)) == int(sent)
    assert len(read_installs(_cache(env)) or ()) == int(sent)


@pytest.mark.usefixtures("terminal")
def test_a_failure_while_sending_keeps_the_note(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(*_: object, **__: object) -> None:
        raise OSError("gone")

    _told(env)
    monkeypatch.setattr(MeshInterface, "sendData", _fail)

    result = install(_daemon())

    assert result.exit_code == ExitCode.PROVISIONING
    assert "may have been sent" in _flat(result)
    assert len(read_installs(_cache(env)) or ()) == 1


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("damage", ["file", "lock"])
def test_a_note_that_cannot_be_taken_back_is_a_warning(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    _told(env)
    refused = mesh_pb2.Routing.Error.PKI_FAILED

    def _answer(packet: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        if damage == "file":
            (_cache(env) / INSTALLS_FILENAME).write_text("{")
        return _routing(packet, refused, sender=_GATEWAY)

    if damage == "lock":

        def _locked(*_: object, **__: object) -> None:
            raise OSError("locked")

        monkeypatch.setattr("meshprovision.cli.dm_install_log.exclusive_lock", _locked)

    result = install(_daemon(_answer))

    assert result.exit_code == ExitCode.PROVISIONING
    assert _flat(result).count("installs.json") == 1


@pytest.mark.usefixtures("terminal")
def test_a_failure_to_take_it_back_is_told_once_also_when_interrupted_later(
    install: Install, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _told(env)
    refused = mesh_pb2.Routing.Error.PKI_FAILED
    close = connection.close_interface
    monkeypatch.setattr(
        connection, "close_interface", lambda iface: (close(iface), _interrupt(signal.SIGINT))
    )

    def _answer(packet: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        (_cache(env) / INSTALLS_FILENAME).write_text("{")
        return _routing(packet, refused, sender=_GATEWAY)

    result = install(_daemon(_answer))

    assert result.exit_code == ExitCode.INTERRUPTED
    assert _flat(result).count("installs.json") == 1


@pytest.mark.usefixtures("terminal")
def test_only_the_note_of_this_run_is_taken_back(install: Install, env: dict[str, str]) -> None:
    _told(env)
    refused = mesh_pb2.Routing.Error.PKI_FAILED
    write_installs(_cache(env), (InstallNote("!deadbe01", time.time() - 3000),))
    later = InstallNote("!deadbe01", time.time() + 1)

    def _answer(packet: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        assert write_installs(_cache(env), (later,))
        return _routing(packet, refused, sender=_GATEWAY)

    install(_daemon(_answer))

    assert read_installs(_cache(env)) == (later,)


@pytest.mark.usefixtures("terminal")
def test_the_id_is_asked_for_when_the_gateway_has_the_same_name(
    install: Install, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    import base64

    from meshprovision.db.keys import KeyRecord
    from meshprovision.db.schema import KeyType, ref_for
    from tests.e2e.test_e2e_dm_seed import _node
    from tests.e2e.test_e2e_dm_transmit import _GATEWAY_KEY

    seed_db(
        nodes=[
            _node("deadbe01", "SAME"),
            _node("deadbe0a", "SAME", firmware_version="2.8.4", authorized_admin_keys=()),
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
    _told(env)

    wrong = install(_daemon(_reply(_OK)), typed="SAME\n")
    right = install(_daemon(_reply(_OK)), typed="!deadbe01\n")

    assert wrong.exit_code == ExitCode.INTERRUPTED
    assert right.exit_code == ExitCode.OK, right.stderr


def test_an_answer_to_install_can_be_imported_but_ask_does_not_offer_it(
    env: dict[str, str], runner: CliRunner, tmp_path: Path
) -> None:
    pasted = tmp_path / "answer.txt"
    pasted.write_text(_OK)

    imported = invoke(runner, ["dm", "import", "deadbe01", "install", str(pasted)], env)
    argv = ["dm", "ask", "deadbe01", "install", "--gateway", "deadbe0a", "--dry-run"]
    asked = invoke(runner, argv, env)

    assert (imported.exit_code, asked.exit_code) == (ExitCode.OK, ExitCode.CONFIG)
    assert "read as install/1" in imported.stderr
    assert read_installs(_cache(env)) == ()


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(
    ("text", "result", "said", "ask"),
    [
        ("ALREADY installed (running this image)", "already_installed", "nothing to do", "ver"),
        ("NOT READY (image incomplete or unverified, see !ota)", "not_ready", "incomplete", "ota"),
        ("BUSY (transfer or seed running, see !ota)", "busy", "is busy", "ota"),
        ("LoRaOTA not running", "not_supported", "no LoRa updates", "ver"),
        (
            "NOT HERE: a LoRaOTA hub only stores packages for other boards",
            "not_supported",
            "no LoRa updates",
            "ver",
        ),
    ],
)
def test_a_node_that_declines_is_told_as_such_and_leaves_no_note(
    install: Install, env: dict[str, str], text: str, result: str, said: str, ask: str
) -> None:
    _told(env)
    before = InstallNote("!deadbe01", time.time() - 3000)
    write_installs(_cache(env), (before,))

    ran = install(_daemon(_reply(text)), "--json")

    assert ran.exit_code == ExitCode.OK, ran.stderr
    assert _document(ran)["result"] == result
    assert said in _flat(ran)
    assert "installs nothing" in _flat(ran)
    assert "is not known" not in _flat(ran)
    assert f"`mesh dm ask deadbe01 {ask} " in _flat(ran)
    assert read_installs(_cache(env)) == (before,)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("switch", ["--json", "--no-hints"])
@pytest.mark.parametrize("text", [_OK, "ERR no image"])
def test_without_the_block_the_sentence_names_what_to_ask(
    install: Install, env: dict[str, str], switch: str, text: str
) -> None:
    _told(env)
    before = (switch,) if switch == "--no-hints" else ()
    after = (switch,) if switch == "--json" else ()

    said = _flat(install(_daemon(_reply(text)), *after, before=before))

    assert "Next:" not in said
    assert "`mesh dm ask deadbe01 ver --gateway deadbe0a --transmit`" in said
    assert "The database follows its answer." in said


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("answers", [["ERR no image"], []])
def test_an_install_nobody_confirmed_is_not_told_as_one(
    install: Install, env: dict[str, str], answers: list[str]
) -> None:
    _told(env)

    said = install(_daemon(*map(_reply, answers))).stderr

    block = said.partition("Next:")[2]
    assert "not known" in block
    assert "to install and reboot" not in block
    assert "mesh dm ask deadbe01 ver" in block

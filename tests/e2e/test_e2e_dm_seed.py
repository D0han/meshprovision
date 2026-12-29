"""``mesh dm seed``, ``seed-stop`` and ``seed-status``: against the fake daemon of ``ask``.

What was sent is read off the link. The confirmation is checked with a stand-in for
``isatty`` only: the prompt, the comparison and the refusals are the real ones.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import signal
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from click.testing import _NamedTextIOWrapper
from meshtastic.mesh_interface import MeshInterface
from meshtastic.protobuf import mesh_pb2

from meshprovision.cli.common import CliContext
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm import airtime
from meshprovision.dm.airtime import JOURNAL_FILENAME, write_journal
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import SEEDS_FILENAME, active_seeds, read_seeds, write_seeds
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import ExitCode
from meshprovision.nodeid import NodeId
from meshprovision.provisioning import connection
from meshprovision.provisioning.fromradio_capture import PacketLog
from meshprovision.remote.plan_types import SeedNote
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon, text_packet
from tests.e2e.test_e2e_dm_transmit import (
    _GATEWAY,
    _GATEWAY_KEY,
    _TARGET_KEY,
    _codes,
    _come_back_as,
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
from tests.hint_lines import next_commands

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

__all__ = ["_short_waits"]  # a fixture

_VERSION = "2.8.4.2612262108"
_BUILD = "rak4631-tiny-router"
_OK = "OK seeding !deadbe02 at 2% airtime; result follows. !ota shows progress"
_STOPPED = "OK seed stopped"
_RESULT = "OTA seed !deadbe02 verified 277/277"
_VERIFIED = (
    "OTA installed 2.8.4.2612262108 277/277 seed\nseed !deadbe02 verified 277/277\n!seed duty 2.0%"
)


def _node(node_id: str, name: str, **fields: Any) -> NodeRecord:
    values: dict[str, Any] = {
        "management": ManagementMode.TEMPLATE,
        "short_name": name,
        "firmware_version": "2.8.4.2612262108",
        "build_env": _BUILD,
        "authorized_admin_keys": ("deadbe0a_pub",),
        **fields,
    }
    return NodeRecord(node_id=node_id, **values)


@pytest.fixture
def seed_nodes(seed_db: Callable[..., Path]) -> Callable[..., Path]:
    def _seed(**target: Any) -> Path:
        fields = {
            "management": ManagementMode.OBSERVED,
            "firmware_version": "2.8.4.2612010000",
            "short_name": "EX02",
            **target,
        }
        return seed_db(
            nodes=[
                _node("deadbe01", "EX01"),
                _node("deadbe02", fields.pop("short_name"), **fields),
                _node("deadbe0a", "GW0A", firmware_version="2.8.4", authorized_admin_keys=()),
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

    return _seed


@pytest.fixture
def nodes(seed_nodes: Callable[..., Path]) -> Path:
    return seed_nodes()


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """STDIN and STDERR of the run are a terminal."""
    monkeypatch.setattr(_NamedTextIOWrapper, "isatty", lambda _: True, raising=False)


Run = Callable[..., "Result"]


@pytest.fixture
def run(
    runner: CliRunner, env: dict[str, str], nodes: Path, monkeypatch: pytest.MonkeyPatch
) -> Run:
    def _run(
        daemon: FakeDaemon,
        *options: str,
        command: tuple[str, ...] = ("seed", "deadbe01", "deadbe02"),
        typed: str | None = "EX02\n",
        before: tuple[str, ...] = (),
        gateway: str = "deadbe0a",
        mode: str | None = "--transmit",
    ) -> Result:
        daemon.install(monkeypatch)
        fingerprint = db_fingerprint(nodes)
        argv = [*before, "dm", *command, "--gateway", gateway, "--host", "192.0.2.1"]
        argv += [] if mode is None else [mode]
        result = invoke(runner, [*argv, *options], env, input=typed)
        assert db_fingerprint(nodes) == fingerprint
        return result

    return _run


_STOP = ("seed-stop", "deadbe01")


def _cache(env: dict[str, str]) -> Path:
    return Path(env["MESHPROVISION_CACHE_DIR"])


def _seeds(env: dict[str, str]) -> tuple[SeedNote, ...] | None:
    return read_seeds(_cache(env))


def _write_note(env: dict[str, str], *, node: str = "!deadbe01", age: float = 7200.0) -> SeedNote:
    note = SeedNote(node, "!deadbe02", time.time() - age, _VERSION)
    assert write_seeds(_cache(env), (note,))
    return note


def _flat(result: Result) -> str:
    return " ".join(result.stderr.split())


def _assert_nothing_happened(daemon: FakeDaemon, env: dict[str, str]) -> None:
    assert daemon.received == []
    assert _journal(env) == []
    assert _seeds(env) == ()


@pytest.mark.usefixtures("terminal")
def test_the_typed_name_sends_exactly_one_command(run: Run, env: dict[str, str]) -> None:
    daemon = _daemon(_reply(_OK))

    result = run(daemon, "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    [packet] = _packets(daemon)
    assert packet.to == 0xDEADBE01
    assert packet.decoded.payload == b"!seed !deadbe02"
    assert (packet.want_ack, packet.pki_encrypted, packet.public_key) == (True, True, _TARGET_KEY)
    document = _document(result)
    assert (document["command"], document["seed_target"]) == ("seed", "!deadbe02")
    assert (document["outcome"], document["result"]) == ("reply", "ok")
    assert document["parts"] == [_OK]
    assert document["parsed"]["parser"] == "seed/1"
    [stored] = _stored(env)
    assert (stored["command"], stored["parts"]) == ("seed", [_OK])
    [charge] = _journal(env)
    assert charge["node_id"] == "deadbe01"
    [note] = _seeds(env) or ()
    assert (note.node, note.target, note.confirmed) == ("!deadbe01", "!deadbe02", True)
    assert abs(note.asked_at - time.time()) < 60
    assert (note.version, note.finished_at) == (_VERSION, None)


@pytest.mark.usefixtures("terminal")
def test_the_question_states_the_cost_and_the_way_out_before_connecting(
    run: Run, env: dict[str, str]
) -> None:
    daemon = _daemon()

    result = run(daemon, typed="no\n")

    said = _flat(result)
    for phrase in (
        "2 %",
        "72 s per hour",
        "twice",
        "exception",
        "hours to days",
        "direct neighbour",
        "`mesh dm seed-stop deadbe01 --gateway deadbe0a",
        "EX01",
        "!deadbe02",
        "EX02",
    ):
        assert phrase in said
    assert result.stdout == ""
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(
    "typed",
    ["ex02\n", "EX0\n", "EX022\n", "EX02 \n", "EX01\n", "y\n", "yes\n", "\n", "!deadbe02\n", ""],
)
def test_anything_but_the_exact_name_sends_nothing(
    run: Run, env: dict[str, str], typed: str
) -> None:
    """The last one is the end of the input (Ctrl-D)."""
    daemon = _daemon(_reply(_OK))

    result = run(daemon, typed=typed)

    assert result.exit_code == ExitCode.INTERRUPTED
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
def test_a_wrong_name_is_not_asked_for_again(run: Run, env: dict[str, str]) -> None:
    daemon = _daemon(_reply(_OK))

    result = run(daemon, typed="nope\nEX02\n")

    assert result.exit_code == ExitCode.INTERRUPTED
    assert "nothing was sent" in _flat(result)
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("option", ["--yes", "-y"])
def test_there_is_no_yes_option(run: Run, env: dict[str, str], option: str) -> None:
    daemon = _daemon(_reply(_OK))

    result = run(daemon, option, typed=None)

    assert result.exit_code == ExitCode.CONFIG
    assert "No such option" in result.stderr
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
def test_assuming_yes_does_not_answer_it(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    build = CliContext.build
    monkeypatch.setattr(CliContext, "build", lambda **kw: build(**kw).with_assume_yes(True))
    daemon = _daemon(_reply(_OK))

    result = run(daemon, typed="\n")

    assert result.exit_code == ExitCode.INTERRUPTED
    _assert_nothing_happened(daemon, env)


@pytest.mark.parametrize("before", [(), ("--interactive",), ("--non-interactive",)])
def test_a_piped_answer_is_refused(run: Run, env: dict[str, str], before: tuple[str, ...]) -> None:
    daemon = _daemon(_reply(_OK))

    result = run(daemon, before=before)

    assert result.exit_code == ExitCode.PROVISIONING
    assert "terminal" in _flat(result)
    _assert_nothing_happened(daemon, env)


@pytest.mark.parametrize("piped", ["<stdin>", "<stderr>"])
def test_both_the_question_and_the_answer_need_the_terminal(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, piped: str
) -> None:
    monkeypatch.setattr(
        _NamedTextIOWrapper, "isatty", lambda self: self.name != piped, raising=False
    )
    daemon = _daemon(_reply(_OK))

    result = run(daemon, before=("--interactive",))

    assert result.exit_code == ExitCode.PROVISIONING
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
def test_non_interactive_wins_over_a_terminal(run: Run, env: dict[str, str]) -> None:
    daemon = _daemon(_reply(_OK))

    result = run(daemon, before=("--non-interactive",))

    assert result.exit_code == ExitCode.PROVISIONING
    _assert_nothing_happened(daemon, env)


@pytest.mark.parametrize("name", ["YES", "ASSUME_YES", "NON_INTERACTIVE", "CONFIRM"])
def test_no_variable_answers_it(run: Run, env: dict[str, str], name: str) -> None:
    env[f"MESHPROVISION_{name}"] = env[f"MESH_{name}"] = env[name] = "EX02"
    daemon = _daemon(_reply(_OK))

    result = run(daemon, before=("--interactive",))

    assert result.exit_code == ExitCode.PROVISIONING
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("name", ["", "  ", "E\x07", "E\u200b2", "EX01"])
def test_a_name_that_cannot_be_typed_or_tells_nothing_apart_is_replaced_by_the_id(
    run: Run, env: dict[str, str], seed_nodes: Callable[..., Path], name: str
) -> None:
    """``EX01`` is the sending node's own name."""
    seed_nodes(short_name=name)

    wrong = run(_daemon(_reply(_OK)), typed=f"{name}\n")
    assert _journal(env) == []
    right = run(_daemon(_reply(_OK)), typed="!deadbe02\n")

    assert wrong.exit_code == ExitCode.INTERRUPTED
    assert right.exit_code == ExitCode.OK, right.stderr


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(
    ("target", "code"),
    [
        ({"build_env": "rak4631"}, "target_no_lora_ota"),
        ({"build_env": ""}, "target_no_lora_ota"),
        ({"build_env": "seeed_solar-tiny-router"}, "build_mismatch"),
        ({"firmware_version": "2.8.4.2612262108"}, "same_version"),
    ],
)
def test_an_offline_refusal_neither_asks_nor_connects(
    run: Run,
    env: dict[str, str],
    seed_nodes: Callable[..., Path],
    target: dict[str, str],
    code: str,
) -> None:
    seed_nodes(**target)
    daemon = _daemon(_reply(_OK))

    result = run(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    document = _document(result)
    assert code in _codes(document)
    assert (document["sent"], document["outcome"], document["result"]) == (False, "not_sent", None)
    assert "Type " not in result.stderr
    _assert_nothing_happened(daemon, env)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(
    ("command", "code"),
    [
        (("seed", "deadbe01", "deadbe01"), "target_is_node"),
        (("seed", "deadbe01", "deadbe77"), "target_not_in_database"),
    ],
)
def test_a_wrong_target_is_refused(
    run: Run, env: dict[str, str], command: tuple[str, ...], code: str
) -> None:
    daemon = _daemon(_reply(_OK))

    result = run(daemon, "--json", command=command)

    assert result.exit_code == ExitCode.PROVISIONING
    assert _codes(_document(result)) == [code]
    _assert_nothing_happened(daemon, env)


@pytest.mark.parametrize("command", [("seed", "deadbe01", "deadbe02"), _STOP])
def test_a_dry_run_asks_nothing_and_writes_nothing(
    run: Run, env: dict[str, str], command: tuple[str, ...]
) -> None:
    daemon = _daemon()

    result = run(daemon, command=command, mode="--dry-run", typed=None)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "Verdict: allowed" in result.stdout
    assert ("2 %" in result.stdout) is (command != _STOP)
    _assert_nothing_happened(daemon, env)


@pytest.mark.parametrize("command", [("seed", "deadbe01", "deadbe02"), _STOP])
def test_a_mode_is_needed(
    runner: CliRunner, env: dict[str, str], nodes: Path, command: tuple[str, ...]
) -> None:
    argv = ["dm", *command, "--gateway", "deadbe0a"]

    neither = invoke(runner, argv, env)
    both = invoke(runner, [*argv, "--dry-run", "--transmit"], env)

    assert (neither.exit_code, both.exit_code) == (ExitCode.CONFIG, ExitCode.CONFIG)
    assert f"mesh dm {command[0]} needs --dry-run or --transmit" in _flat(neither)


# --- the note ---------------------------------------------------------------------


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("node", ["!deadbe01", "!deadbe0a"])
def test_one_transfer_at_a_time(run: Run, env: dict[str, str], node: str) -> None:
    note = _write_note(env, node=node)
    daemon = _daemon(_reply(_OK))

    result = run(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _codes(_document(result)) == ["seed_active"]
    assert daemon.received == []
    assert _seeds(env) == (note,)


@pytest.mark.usefixtures("terminal")
def test_a_transfer_another_run_noted_while_connecting_counts(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from meshprovision.cli import dm_transmit

    original = dm_transmit.live_findings

    def _meanwhile(*args: Any, **kwargs: Any) -> Any:
        _write_note(env, age=1.0)
        return original(*args, **kwargs)

    monkeypatch.setattr(dm_transmit, "live_findings", _meanwhile)
    daemon = _daemon(_reply(_OK))

    result = run(daemon, "--json")

    assert _codes(_document(result)) == ["seed_active"]
    assert (_packets(daemon), _journal(env)) == ([], [])


@pytest.mark.usefixtures("terminal")
def test_a_finished_transfer_makes_room_and_its_note_is_replaced(
    run: Run, env: dict[str, str], runner: CliRunner, tmp_path: Path
) -> None:
    old = _write_note(env)
    pasted = tmp_path / "ota.txt"
    pasted.write_text(_VERIFIED)
    invoke(runner, ["dm", "import", "deadbe01", "ota", str(pasted)], env)

    result = run(_daemon(_reply(_OK)))

    assert result.exit_code == ExitCode.OK, result.stderr
    [note] = _seeds(env) or ()
    assert note.asked_at > old.asked_at


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("text", ["no such neighbour", "Not OK", "seeding"])
def test_an_answer_of_another_form_claims_nothing(run: Run, env: dict[str, str], text: str) -> None:
    result = run(_daemon(_reply(text)), "--json")

    assert result.exit_code == ExitCode.OK  # a reply came
    document = _document(result)
    assert (document["outcome"], document["result"]) == ("reply", "unknown")
    assert document["parts"] == [text]
    assert "is not known" in _flat(result)
    [note] = _seeds(env) or ()  # it may have started all the same
    assert not note.confirmed


@pytest.mark.usefixtures("terminal")
def test_no_answer_keeps_the_note(run: Run, env: dict[str, str]) -> None:
    result = run(_daemon())

    assert result.exit_code == ExitCode.PROVISIONING
    assert "is not known" in _flat(result)
    assert "mesh dm ask deadbe01 ota" in _flat(result)
    [note] = _seeds(env) or ()
    assert not note.confirmed


@pytest.mark.usefixtures("terminal")
def test_a_command_the_gateway_did_not_send_leaves_no_note(run: Run, env: dict[str, str]) -> None:
    refused = mesh_pb2.Routing.Error.PKI_FAILED

    result = run(_daemon(lambda packet: _routing(packet, refused, sender=_GATEWAY)))

    assert result.exit_code == ExitCode.PROVISIONING
    assert len(_journal(env)) == 1
    assert _seeds(env) == ()
    assert "the gateway reports that it did not send !seed !deadbe02" in _flat(result).lower()
    assert "!deadbe01 does not know of it" in _flat(result)
    assert "is not known" not in _flat(result)


@pytest.mark.usefixtures("terminal")
def test_an_unacknowledged_command_may_have_arrived(run: Run, env: dict[str, str]) -> None:
    """The gateway sent it, and heard nothing back."""
    unheard = mesh_pb2.Routing.Error.MAX_RETRANSMIT

    result = run(_daemon(lambda packet: _routing(packet, unheard, sender=_GATEWAY)))

    assert result.exit_code == ExitCode.PROVISIONING
    assert "did not send" not in _flat(result)
    assert "is not known" in _flat(result)
    assert len(_seeds(env) or ()) == 1


def test_a_stop_the_gateway_did_not_send_is_told_as_such(run: Run, env: dict[str, str]) -> None:
    note = _write_note(env)
    refused = mesh_pb2.Routing.Error.PKI_FAILED

    result = run(
        _daemon(lambda packet: _routing(packet, refused, sender=_GATEWAY)),
        command=_STOP,
        typed=None,
    )

    assert result.exit_code == ExitCode.PROVISIONING
    assert "the gateway reports that it did not send !seed stop" in _flat(result).lower()
    assert "goes on if it was sending" in _flat(result)
    assert "is not known" not in _flat(result)
    assert _seeds(env) == (note,)


@pytest.mark.usefixtures("terminal")
def test_a_live_refusal_leaves_no_note(run: Run, env: dict[str, str]) -> None:
    daemon = _daemon(settings=_settings(target_key=None))

    result = run(daemon, "--json")

    assert _codes(_document(result)) == ["target_unknown_to_gateway"]
    assert (_packets(daemon), _journal(env), _seeds(env)) == ([], [], ())


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("name", ["write_seeds", "read_seeds"])
def test_without_a_note_nothing_is_sent_or_charged(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    failed = False if name == "write_seeds" else None
    monkeypatch.setattr(f"meshprovision.cli.dm_seed_log.{name}", lambda *_: failed)
    daemon = _daemon(_reply(_OK))

    result = run(daemon, "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _codes(_document(result)) == ["journal_not_written"]
    assert "seeds.json" in _document(result)["refusals"][0]["message"]
    assert "could not be updated" not in _flat(result)
    assert (_packets(daemon), _journal(env)) == ([], [])


@pytest.mark.usefixtures("terminal")
def test_without_a_charge_nothing_is_sent_and_the_note_is_taken_back(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.cli.dm_transmit.write_journal", lambda *_: False)
    daemon = _daemon(_reply(_OK))

    result = run(daemon, "--json")

    assert _codes(_document(result)) == ["journal_not_written"]
    assert (_packets(daemon), _seeds(env)) == ([], ())


@pytest.mark.usefixtures("terminal")
def test_a_link_lost_before_the_send_takes_the_note_back(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    daemon = _daemon(_reply("x"))
    drop = _come_back_as(daemon, 0xDEADBE77)

    def _write(*args: Any) -> bool:
        written = airtime.write_journal(*args)
        drop()
        return written

    monkeypatch.setattr("meshprovision.cli.dm_transmit.write_journal", _write)

    result = run(daemon)

    assert result.exit_code == ExitCode.PROVISIONING
    assert (_packets(daemon), len(_journal(env)), _seeds(env)) == ([], 1, ())


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("when", ["writing", "charged", "waiting"])
def test_an_interrupt_keeps_the_note_only_when_the_command_may_be_out(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    take = PacketLog.take
    daemon = _daemon()

    def _write(*args: Any) -> bool:
        assert airtime.write_journal(*args)
        _interrupt(signal.SIGINT)
        return True

    def _take(self: PacketLog, *, timeout: float) -> Any:
        if when == "charged" or timeout > 0:
            _interrupt(signal.SIGINT)
        return take(self, timeout=timeout)

    if when == "writing":
        monkeypatch.setattr("meshprovision.cli.dm_transmit.write_journal", _write)
    else:
        monkeypatch.setattr(PacketLog, "take", _take)

    result = run(daemon)

    assert result.exit_code == ExitCode.INTERRUPTED
    sent = when == "waiting"
    assert len(_packets(daemon)) == int(sent)
    assert len(_seeds(env) or ()) == int(sent)
    assert ("!seed !deadbe02 was sent" in _flat(result)) is sent


@pytest.mark.usefixtures("terminal")
def test_a_failure_while_sending_keeps_the_note(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def _fail(*_: object, **__: object) -> None:
        raise OSError("gone")

    monkeypatch.setattr(MeshInterface, "sendData", _fail)

    result = run(_daemon())

    assert result.exit_code == ExitCode.PROVISIONING
    assert "may have been sent" in _flat(result)
    assert len(_seeds(env) or ()) == 1


def _finished(env: dict[str, str], note: SeedNote) -> None:
    text = _VERIFIED.replace("deadbe02", note.target.removeprefix("!"))
    node = NodeId.from_hex(note.node.removeprefix("!"))
    ReplyStore(_cache(env) / REPLIES_DIRNAME).add(node, DmCommand.OTA, [text])


@pytest.mark.usefixtures("terminal")
def test_finished_notes_of_other_nodes_stay_and_the_nodes_own_comes_back(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    others = SeedNote("!deadbe0a", "!deadbe02", time.time() - 7200, _VERSION)
    own = SeedNote("!deadbe01", "!deadbe02", time.time() - 7200, _VERSION)
    write_seeds(_cache(env), (others, own))
    for note in (others, own):
        _finished(env, note)

    with monkeypatch.context() as patch:
        patch.setattr("meshprovision.cli.dm_transmit.write_journal", lambda *_: False)
        run(_daemon(_reply(_OK)))
    back = _seeds(env) or ()
    assert [dataclasses.replace(note, finished_at=None, state="") for note in back] == [others, own]
    assert all(note.finished_at for note in back)
    _forget_replies(env)
    result = run(_daemon(_reply(_OK)))

    assert result.exit_code == ExitCode.OK, result.stderr
    kept, new = _seeds(env) or ()
    assert kept == back[0]
    assert (new.asked_at > own.asked_at, new.finished_at) == (True, None)


def _forget_replies(env: dict[str, str]) -> None:
    for path in (_cache(env) / REPLIES_DIRNAME).glob("*.json"):
        path.unlink()


@pytest.mark.parametrize("way", ["import", "ask", "listen"])
def test_a_finished_transfer_stays_finished_without_the_reply(
    run: Run, env: dict[str, str], runner: CliRunner, tmp_path: Path, way: str
) -> None:
    """However the reply came: the store keeps only the newest ones."""
    note = _write_note(env)
    if way == "import":
        (tmp_path / "ota.txt").write_text(_VERIFIED)
        invoke(runner, ["dm", "import", "deadbe01", "ota", str(tmp_path / "ota.txt")], env)
    elif way == "ask":
        run(_daemon(_reply(_VERIFIED)), command=("ask", "deadbe01", "ota"), typed=None)
    else:
        daemon = FakeDaemon(packets=lambda: [text_packet(_VERIFIED, key=_TARGET_KEY)])
        run(daemon, "--for", "1s", command=("listen",), typed=None, mode=None)
    [stored] = _stored(env)
    _forget_replies(env)

    [after] = _seeds(env) or ()
    assert stored["parts"] == [_VERIFIED]
    assert after.finished_at is not None
    assert dataclasses.replace(after, finished_at=None, state="") == note
    assert active_seeds(_cache(env)) == ()
    assert "; finished: " in _flat(_status(runner, env))


def test_a_reply_that_finishes_nothing_leaves_the_note(
    env: dict[str, str], runner: CliRunner, tmp_path: Path
) -> None:
    """The old line of an earlier transfer: NODE holds another version by now."""
    note = _write_note(env)
    pasted = tmp_path / "ota.txt"
    pasted.write_text(_VERIFIED.replace(_VERSION, "2.8.4.2612010000"))

    result = invoke(runner, ["dm", "import", "deadbe01", "ota", str(pasted)], env)

    assert result.exit_code == ExitCode.OK
    assert _seeds(env) == (note,)
    assert not (_cache(env) / f"{JOURNAL_FILENAME}.lock").exists()  # nothing to write


def test_only_the_first_reply_finishes_a_transfer_and_only_that_of_its_node(
    env: dict[str, str], runner: CliRunner, tmp_path: Path
) -> None:
    now = time.time()
    done = SeedNote("!deadbe01", "!deadbe02", now - 7200, _VERSION, finished_at=now - 3600)
    running = SeedNote("!deadbe0a", "!deadbe02", now - 7200, _VERSION)
    write_seeds(_cache(env), (done, running))
    pasted = tmp_path / "ota.txt"
    pasted.write_text(_VERIFIED)

    invoke(runner, ["dm", "import", "deadbe01", "ota", str(pasted)], env)
    again = _seeds(env)
    invoke(runner, ["dm", "import", "deadbe0a", "ota", str(pasted)], env)
    first, second = _seeds(env) or ()

    assert again == (done, running)
    assert first == done
    assert second.finished_at is not None


@pytest.mark.parametrize("damage", ["write", "lock", "file"])
def test_a_finish_that_cannot_be_noted_is_a_warning(
    env: dict[str, str],
    runner: CliRunner,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    damage: str,
) -> None:
    note = _write_note(env)
    if damage == "write":
        monkeypatch.setattr("meshprovision.cli.dm_seed_log.write_seeds", lambda *_: False)
    elif damage == "file":  # between the look without the lock and the one with it
        looks = iter([(note,), None])
        monkeypatch.setattr("meshprovision.cli.dm_seed_log.read_seeds", lambda _: next(looks))
    else:

        def _locked(*_: object, **__: object) -> None:
            raise OSError("locked")

        monkeypatch.setattr("meshprovision.cli.dm_seed_log.exclusive_lock", _locked)
    pasted = tmp_path / "ota.txt"
    pasted.write_text(_VERIFIED)

    result = invoke(runner, ["dm", "import", "deadbe01", "ota", str(pasted)], env)

    assert result.exit_code == ExitCode.OK
    assert "seeds.json" in _flat(result)
    assert (_seeds(env), len(_stored(env))) == ((note,), 1)
    assert active_seeds(_cache(env)) == ()  # by the reply, while it is there


@pytest.mark.parametrize(
    ("command", "text", "line"),
    [
        ("seed", _OK, "answer: ok"),
        ("seed-stop", "NO seed running", "answer: none_running"),
        ("seed", "NOT DIRECT !deadbe02 (see !directs)", "answer: not_direct"),
    ],
)
def test_an_answer_to_a_seed_command_is_imported_and_shown(
    env: dict[str, str], runner: CliRunner, tmp_path: Path, command: str, text: str, line: str
) -> None:
    pasted = tmp_path / "answer.txt"
    pasted.write_text(text)

    imported = invoke(runner, ["dm", "import", "deadbe01", command, str(pasted)], env)
    shown = invoke(runner, ["dm", "show", "deadbe01"], env)

    assert imported.exit_code == ExitCode.OK, imported.stderr
    for result in (imported, shown):
        assert f"read as {command}/1" in result.stderr
        assert line in result.stderr
    assert _seeds(env) == ()  # what was asked in the phone app is not noted


@pytest.mark.parametrize("command", ["seed", "ota"])
def test_a_pasted_result_ends_the_noted_transfer(
    env: dict[str, str], runner: CliRunner, tmp_path: Path, nodes: Path, command: str
) -> None:
    assert nodes.is_file()
    _write_note(env)
    pasted = tmp_path / "answer.txt"
    pasted.write_text(_RESULT)

    result = invoke(runner, ["dm", "import", "deadbe01", command, str(pasted)], env)
    status = invoke(runner, ["dm", "seed-status"], env)

    assert "read as seed-result/1" in result.stderr
    assert next_commands(result.stderr) == [
        "mesh dm ask deadbe02 ota --gateway <GATEWAY> --dry-run"
    ]
    [note] = _seeds(env) or ()
    assert (note.state, note.received) == ("verified", True)
    assert "finished: verified" in _flat(status)


def test_the_status_of_a_transfer_that_failed_claims_no_image(
    env: dict[str, str], runner: CliRunner, nodes: Path
) -> None:
    assert nodes.is_file()
    _write_note(env)
    ReplyStore(_cache(env) / REPLIES_DIRNAME).add(
        NodeId.from_hex("deadbe01"), None, ["OTA seed !deadbe02 timeout 5/277"]
    )

    text = invoke(runner, ["dm", "seed-status"], env)
    document = invoke(runner, ["dm", "seed-status", "--json"], env)

    assert "over, not finished: timeout" in _flat(text)
    assert "got the whole image" not in _flat(text)
    [seed] = json.loads(document.stdout)["seeds"]
    assert seed["state"] == "timeout"
    assert active_seeds(_cache(env)) == ()


_DECLINED = [
    ("NO IMAGE to seed (needs a ready or installed one, see !ota)", "no_image", "ota"),
    ("NO PACKAGE  (see !ota for #n, or a unique sha8 prefix)", "no_image", "ota"),
    ("LoRaOTA not running", "not_supported", "ver"),
    ("LoRaOTA not supported on this build", "not_supported", "ver"),
    ("NOT DIRECT !deadbe02 (see !directs)", "not_direct", "directs"),
    ("BAD ID !deadbe02", "bad_id", "directs"),
]


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize(("text", "result", "ask"), _DECLINED)
def test_a_node_that_declines_leaves_no_note_and_is_no_success(
    run: Run, env: dict[str, str], text: str, result: str, ask: str
) -> None:
    said = run(_daemon(_reply(text)))
    # As if the 60 s between two commands were over.
    (_cache(env) / JOURNAL_FILENAME).unlink()
    document = run(_daemon(_reply(text)), "--json")

    assert said.exit_code == ExitCode.OK, said.stderr
    assert "did not start it" in _flat(said)
    assert "answered OK" not in _flat(said)
    first = next_commands(said.stderr)[0]
    record = " --record" if ask == "ver" else ""
    assert first == (
        f"mesh dm ask deadbe01 {ask} --gateway deadbe0a --host 192.0.2.1 --transmit{record}"
    )
    assert _document(document)["result"] == result
    assert f"`mesh dm ask deadbe01 {ask} " in _flat(document)
    assert _seeds(env) == ()


@pytest.mark.usefixtures("terminal")
def test_a_node_that_declines_brings_the_earlier_note_back(run: Run, env: dict[str, str]) -> None:
    ended = SeedNote(
        "!deadbe01", "!deadbe02", time.time() - 7200, _VERSION, True, time.time() - 60, "timeout"
    )
    write_seeds(_cache(env), (ended,))

    run(_daemon(_reply(_DECLINED[0][0])))

    assert _seeds(env) == (ended,)


_BUSY = "BUSY (another transfer or seed running, see !ota)"


@pytest.mark.usefixtures("terminal")
def test_a_busy_node_keeps_the_note_until_it_says_that_nothing_runs(
    run: Run, env: dict[str, str], runner: CliRunner
) -> None:
    ended = SeedNote(
        "!deadbe01", "!deadbe02", time.time() - 7200, _VERSION, True, time.time() - 60, "timeout"
    )
    write_seeds(_cache(env), (ended,))

    said = run(_daemon(_reply(_BUSY)))

    assert said.exit_code == ExitCode.OK, said.stderr
    assert "did not start it: it is busy" in _flat(said)
    assert "no other transfer" in _flat(said)
    assert "notes no transfer" not in _flat(said)
    assert next_commands(said.stderr)[0].startswith("mesh dm ask deadbe01 ota ")
    [note] = _seeds(env) or ()
    assert (note.state, note.confirmed, note.finished_at) == ("busy", False, None)
    assert active_seeds(_cache(env)) == (note,)
    status = _status(runner, env)
    assert "answered that it was busy" in _flat(status)
    assert next_commands(status.stderr) == [
        "mesh dm ask deadbe01 ota --gateway <GATEWAY> --dry-run"
    ]

    later = datetime.now(tz=UTC) + timedelta(minutes=2)
    ReplyStore(_cache(env) / REPLIES_DIRNAME, clock=lambda: later).add(
        NodeId.from_hex("deadbe01"), DmCommand.OTA, ["OTA none\n!seed duty 2.0%"]
    )

    assert active_seeds(_cache(env)) == ()
    assert "over, not finished: busy" in _flat(_status(runner, env))


def test_a_noted_busy_node_holds_the_next_transfer_back_and_is_not_blamed(
    run: Run, env: dict[str, str]
) -> None:
    note = SeedNote("!deadbe0a", "!deadbe02", time.time() - 600, _VERSION, state="busy")
    write_seeds(_cache(env), (note,))

    result = run(FakeDaemon(), typed=None, mode="--dry-run")

    assert result.exit_code != ExitCode.OK
    assert "answered that it was busy" in result.stdout
    assert "shows no transfer" in result.stdout


@pytest.mark.parametrize("text", ["LoRaOTA not running", "LoRaOTA not supported on this build"])
def test_a_node_without_the_updater_sends_nothing_so_a_stop_clears_the_note(
    run: Run, env: dict[str, str], text: str
) -> None:
    _write_note(env)

    result = run(_daemon(_reply(text)), "--json", command=_STOP, typed=None)

    assert _document(result)["result"] == "not_supported"
    assert "is not known" not in _flat(result)
    assert _seeds(env) == ()


@pytest.mark.usefixtures("terminal")
def test_a_transfer_that_runs_already_is_noted_and_no_error(run: Run, env: dict[str, str]) -> None:
    result = run(_daemon(_reply("ALREADY seeding !deadbe02")), "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _document(result)["result"] == "already"
    assert "the same transfer" in _flat(result)
    assert "goes to the node that started it" in _flat(result)
    assert "writes to the gateway" not in _flat(result)
    assert "is not known" not in _flat(result)
    [note] = _seeds(env) or ()
    assert note.confirmed


@pytest.mark.usefixtures("terminal")
def test_an_answer_about_another_receiver_confirms_nothing(run: Run, env: dict[str, str]) -> None:
    result = run(_daemon(_reply(_OK.replace("deadbe02", "deadbe09"))), "--json")

    assert _document(result)["result"] == "unknown"
    [note] = _seeds(env) or ()
    assert not note.confirmed


def test_a_result_that_comes_with_another_answer_leads_on(run: Run, env: dict[str, str]) -> None:
    _write_note(env)

    result = run(
        _daemon(_reply("OTA seed !deadbe02 refused 0/277")),
        command=("ask", "deadbe01", "help"),
        typed=None,
    )

    assert next_commands(result.stderr)[0] == (
        "mesh dm seed deadbe01 deadbe02 --gateway deadbe0a --dry-run"
    )
    [note] = _seeds(env) or ()
    assert note.state == "refused"


@pytest.mark.usefixtures("terminal")
def test_a_note_another_run_removed_meanwhile_does_not_come_back(
    run: Run, env: dict[str, str]
) -> None:
    def _answer(_: mesh_pb2.MeshPacket) -> mesh_pb2.FromRadio:
        assert write_seeds(_cache(env), ())
        return _reply(_OK)

    result = run(_daemon(_answer))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _seeds(env) == ()


def test_a_note_that_cannot_be_removed_is_told_once_also_when_interrupted_later(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    (_cache(env) / "dm").mkdir(parents=True)
    (_cache(env) / SEEDS_FILENAME).write_text("{")
    close = connection.close_interface
    monkeypatch.setattr(
        connection, "close_interface", lambda iface: (close(iface), _interrupt(signal.SIGINT))
    )

    result = run(_daemon(_reply(_STOPPED)), command=_STOP, typed=None)

    assert result.exit_code == ExitCode.INTERRUPTED
    assert _flat(result).count("seeds.json") == 1


# --- stopping ---------------------------------------------------------------------


def test_a_confirmed_stop_removes_the_note_of_that_node_only(run: Run, env: dict[str, str]) -> None:
    other = SeedNote("!deadbe0a", "!deadbe02", time.time(), _VERSION)
    write_seeds(_cache(env), (SeedNote("!deadbe01", "!deadbe02", time.time(), _VERSION), other))
    daemon = _daemon(_reply(_STOPPED))

    result = run(daemon, "--json", command=_STOP, typed=None)

    assert result.exit_code == ExitCode.OK, result.stderr
    [packet] = _packets(daemon)
    assert packet.decoded.payload == b"!seed stop"
    assert _document(result)["result"] == "ok"
    assert _seeds(env) == (other,)
    assert len(_journal(env)) == 1
    assert [stored["command"] for stored in _stored(env)] == ["seed-stop"]


@pytest.mark.parametrize("answers", [(), ("nothing to stop",)])
def test_an_unconfirmed_stop_keeps_the_note(
    run: Run, env: dict[str, str], answers: tuple[str, ...]
) -> None:
    note = _write_note(env)

    result = run(_daemon(*map(_reply, answers)), command=_STOP, typed=None)

    assert result.exit_code == (ExitCode.OK if answers else ExitCode.PROVISIONING)
    assert "is not known" in _flat(result)
    assert _seeds(env) == (note,)


@pytest.mark.parametrize("noted", [True, False])
def test_a_node_that_sends_nothing_clears_the_note_without_a_warning(
    run: Run, env: dict[str, str], noted: bool
) -> None:
    """``NO seed running``, as a real node answered ``!seed stop`` while it sent nothing."""
    other = SeedNote("!deadbe0a", "!deadbe02", time.time(), _VERSION)
    write_seeds(_cache(env), (other,))
    if noted:
        mine = SeedNote("!deadbe01", "!deadbe02", time.time() - 7200, _VERSION)
        write_seeds(_cache(env), (mine, other))

    result = run(_daemon(_reply("NO seed running")), "--json", command=_STOP, typed=None)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _document(result)["result"] == "none_running"
    assert "is not known" not in _flat(result)
    assert "sends no image" in _flat(result)
    assert _seeds(env) == (other,)


@pytest.mark.usefixtures("terminal")
def test_no_seed_running_is_no_known_answer_to_seed_itself(run: Run, env: dict[str, str]) -> None:
    result = run(_daemon(_reply("NO seed running")), "--json")

    assert _document(result)["result"] == "unknown"
    assert len(_seeds(env) or ()) == 1


def test_a_stop_works_without_a_note(run: Run, env: dict[str, str]) -> None:
    """The transfer may have been started from the phone app."""
    result = run(_daemon(_reply(_STOPPED)), command=_STOP, typed=None)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _seeds(env) == ()


@pytest.mark.parametrize("damage", ["file", "write", "lock"])
def test_a_note_that_cannot_be_removed_is_a_warning(
    run: Run, env: dict[str, str], monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    _write_note(env)
    if damage == "file":
        (_cache(env) / SEEDS_FILENAME).write_text("{")
    elif damage == "write":
        monkeypatch.setattr("meshprovision.cli.dm_seed_log.write_seeds", lambda *_: False)
    else:

        def _locked(*_: object, **__: object) -> None:
            raise OSError("locked")

        monkeypatch.setattr("meshprovision.cli.dm_seed_log.exclusive_lock", _locked)

    result = run(_daemon(_reply(_STOPPED)), command=_STOP, typed=None)

    assert result.exit_code == ExitCode.OK
    assert _flat(result).count("seeds.json") == 1


def test_a_stop_goes_out_with_the_budget_spent_and_is_charged(
    run: Run, env: dict[str, str]
) -> None:
    earlier = airtime.AirtimeCharge(time.time() - 600, "!deadbe01", 36.0)
    write_journal(_cache(env), (earlier,))
    daemon = _daemon(_reply(_STOPPED))

    result = run(daemon, "--json", command=_STOP, typed=None)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert (len(_packets(daemon)), len(_journal(env))) == (1, 2)


def test_a_stop_is_refused_within_a_minute_of_the_last_command(
    run: Run, env: dict[str, str]
) -> None:
    write_journal(_cache(env), (airtime.AirtimeCharge(time.time(), "!deadbe01", 1.0),))
    daemon = _daemon(_reply(_STOPPED))

    result = run(daemon, "--json", command=_STOP, typed=None)

    assert _codes(_document(result)) == ["too_soon"]
    assert daemon.received == []


# --- the status -------------------------------------------------------------------


def _status(runner: CliRunner, env: dict[str, str], *options: str) -> Result:
    return invoke(runner, ["dm", "seed-status", *options], env)


def test_the_status_without_any_transfer(runner: CliRunner, env: dict[str, str]) -> None:
    text, document = _status(runner, env), _status(runner, env, "--json")

    assert (text.exit_code, document.exit_code) == (ExitCode.OK, ExitCode.OK)
    assert "No transfer" in _flat(text)
    assert json.loads(document.stdout) == {"seeds": []}
    assert not (_cache(env) / "dm").exists()


def test_the_status_shows_who_sends_to_whom_and_the_last_ota_reply(
    runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    note = _write_note(env)
    before = _status(runner, env)
    pasted = tmp_path / "ota.txt"
    pasted.write_text(_VERIFIED + "\nmore\x1b[2J")
    invoke(runner, ["dm", "import", "deadbe01", "ota", str(pasted)], env)
    after, document = _status(runner, env), _status(runner, env, "--json")

    assert "!deadbe01 -> !deadbe02" in before.stderr
    assert "did not confirm" in _flat(before)
    assert "No !ota reply" in _flat(before)
    assert "seed !deadbe02 verified 277/277" in after.stderr
    assert "finished" in _flat(after)
    assert "\x1b" not in after.stderr
    [seed] = json.loads(document.stdout)["seeds"]
    assert (seed["node_id"], seed["target_id"], seed["confirmed"]) == (
        "deadbe01",
        "deadbe02",
        False,
    )
    assert seed["asked_at"].endswith("+00:00")
    assert seed["finished_at"].endswith("+00:00")
    assert seed["version"] == _VERSION
    assert seed["last_ota"]["parsed"]["fields"]["seed_state"] == "verified"
    [kept] = _seeds(env) or ()
    assert dataclasses.replace(kept, finished_at=None, state="") == note


@pytest.mark.parametrize(("age", "older"), [(60.0, False), (-60.0, True)])
def test_an_ota_reply_older_than_the_transfer_is_marked(
    runner: CliRunner, env: dict[str, str], age: float, older: bool
) -> None:
    _write_note(env, age=age)
    ReplyStore(_cache(env) / REPLIES_DIRNAME).add(
        NodeId.from_hex("deadbe01"), DmCommand.OTA, [_VERIFIED]
    )

    result = _flat(_status(runner, env))

    assert ("from before this transfer" in result) is older
    assert ("; finished: " in result) is not older


def test_an_unreadable_status_is_an_error_not_an_empty_one(
    runner: CliRunner, env: dict[str, str]
) -> None:
    _write_note(env)
    (_cache(env) / SEEDS_FILENAME).write_text("{")

    result = _status(runner, env, "--json")

    assert result.exit_code == ExitCode.DATASOURCE
    assert result.stdout == ""
    assert JOURNAL_FILENAME not in result.stderr


@pytest.mark.parametrize(("percent", "told"), [("12", True), ("2", False)])
def test_the_status_and_show_tell_an_unusual_share_of_the_channel(
    runner: CliRunner, env: dict[str, str], percent: str, told: bool
) -> None:
    _write_note(env)
    text = (
        f"OTA installed {_VERSION} 277/277 seed\nseed !deadbe02 sending 5/277 zigzag {percent}% x3"
    )
    ReplyStore(_cache(env) / REPLIES_DIRNAME).add(
        NodeId.from_hex("deadbe01"), DmCommand.OTA, [text]
    )

    status = _status(runner, env)
    shown = invoke(runner, ["dm", "show", "deadbe01"], env)

    assert ("It sends at 12 % airtime, not the usual 2 %" in _flat(status)) is told
    assert f"seed_airtime_percent: {percent}.0" in shown.stderr
    assert "seed_repeat: 3" in shown.stderr
    assert "not read" not in shown.stderr


@pytest.mark.parametrize("over", [True, False])
def test_the_status_tells_no_share_of_a_transfer_that_is_over_or_another(
    runner: CliRunner, env: dict[str, str], over: bool
) -> None:
    note = SeedNote("!deadbe01", "!deadbe02", time.time() + (-60 if over else 60), _VERSION)
    ended = dataclasses.replace(note, finished_at=time.time() - 1, state="timeout")
    write_seeds(_cache(env), (ended if over else note,))
    text = f"OTA installed {_VERSION} 277/277 seed\nseed !deadbe02 sending 5/277 zigzag 12% x3"
    ReplyStore(_cache(env) / REPLIES_DIRNAME).add(
        NodeId.from_hex("deadbe01"), DmCommand.OTA, [text]
    )

    assert "airtime, not the usual" not in _flat(_status(runner, env))

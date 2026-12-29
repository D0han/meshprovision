"""The ``Next:`` block of whole commands: what it says, where it goes and when it is absent.

That every command it names exists is checked by ``invoke`` for each run of the e2e tests.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from meshtastic.protobuf import mesh_pb2

from meshprovision.db.nodes import NodeRecord
from meshprovision.dm.airtime import JOURNAL_FILENAME
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import write_seeds
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import CacheError, ExitCode
from meshprovision.nodeid import NodeId
from meshprovision.remote.plan_types import SeedNote
from tests.e2e.conftest import invoke
from tests.e2e.test_e2e_dm_seed import (
    _OK as _SEED_OK,
)
from tests.e2e.test_e2e_dm_seed import (  # noqa: F401  (fixtures)
    _STOPPED,
    nodes,
    run,
    seed_nodes,
    terminal,
)
from tests.e2e.test_e2e_dm_transmit import (
    _TARGET,
    _VER,
    _daemon,
    _reply,
    _routing,
    _seed,
    _short_waits,
)
from tests.hint_lines import next_block, next_commands

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

__all__ = ["_short_waits"]

_READY = "OTA ready 2.8.4.2612281054 277/277 seed\nnode ready\n!seed duty 2.0%"
_SENDING = (
    "OTA installed 2.8.4.2612262108 277/277 seed\nseed !deadbe02 sending 100/277\n!seed duty 2.0%"
)
_VERIFIED = (
    "OTA installed 2.8.4.2612262108 277/277 seed\nseed !deadbe02 verified 277/277\n!seed duty 2.0%"
)
_VIA = "--gateway deadbe0a --host 192.0.2.1"


def _ask(run: Callable[..., Result], daemon: Any, command: str, *more: str) -> Result:  # noqa: F811
    result = run(daemon, *more, command=("ask", "deadbe01", command), typed=None)
    assert result.stdout == "" or "--json" in more
    return result


def test_the_block_after_an_ota_answer_that_is_ready(
    run: Callable[..., Result],  # noqa: F811
) -> None:
    result = _ask(run, _daemon(_reply(_READY)), "ota")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert next_block(result.stderr) == (
        "Next:\n"
        "  - deadbe01 holds all of 2.8.4.2612281054. Wait 60 s, then install it. It reboots and "
        "is gone for about a minute. mesh first asks you to type its short name:\n"
        f"      mesh dm install deadbe01 {_VIA} --transmit\n"
    )


@pytest.mark.parametrize(
    ("text", "commands"),
    [
        (
            _SENDING,
            [f"mesh dm ask deadbe01 ota {_VIA} --transmit", "mesh dm progress deadbe01"],
        ),
        (_VERIFIED, ["mesh dm ask deadbe02 ota --gateway deadbe0a --dry-run"]),
    ],
)
def test_an_ota_answer_leads_on_by_its_state(
    run: Callable[..., Result],  # noqa: F811
    env: dict[str, str],
    text: str,
    commands: list[str],
) -> None:
    result = _ask(run, _daemon(_reply(text)), "ota")

    assert next_commands(result.stderr) == commands


def test_a_ver_answer_that_differs_leads_to_record_and_one_that_was_recorded_does_not(
    runner: CliRunner,
    env: dict[str, str],
    run: Callable[..., Result],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env["MESHPROVISION_NO_AUTO_RECORD"] = "1"
    first = _ask(run, _daemon(*(_reply(part) for part in _VER)), "ver")

    ota = f"mesh dm ask deadbe01 ota {_VIA} --transmit"
    assert next_commands(first.stderr) == ["mesh dm record deadbe01", ota]

    # As if the 60 s between two commands were over.
    (Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME).unlink()
    _daemon(*(_reply(part) for part in _VER)).install(monkeypatch)
    argv = ["dm", "ask", "deadbe01", "ver", *_VIA.split(), "--transmit", "--record"]
    second = invoke(runner, argv, env)

    assert second.exit_code == ExitCode.OK, second.stderr
    assert next_commands(second.stderr) == [ota]


def test_silence_leads_to_listening_and_one_retry(
    run: Callable[..., Result],  # noqa: F811
    env: dict[str, str],
) -> None:
    result = _ask(run, _daemon(), "ver")

    assert result.exit_code == ExitCode.PROVISIONING
    assert "Usual causes" in next_block(result.stderr)
    assert next_commands(result.stderr) == [
        f"mesh dm listen {_VIA}",
        f"mesh dm ask deadbe01 ver {_VIA} --transmit",
    ]


def test_a_refusal_by_the_node_is_not_answered_with_a_retry(
    run: Callable[..., Result],  # noqa: F811
) -> None:
    error = mesh_pb2.Routing.Error.PKI_UNKNOWN_PUBKEY
    result = _ask(run, _daemon(lambda packet: _routing(packet, error, sender=_TARGET)), "ver")

    assert "the mesh reports" in result.stderr
    assert next_block(result.stderr) == ""


def test_a_message_nobody_confirmed_is_silence(
    run: Callable[..., Result],  # noqa: F811
) -> None:
    error = mesh_pb2.Routing.Error.MAX_RETRANSMIT
    result = _ask(run, _daemon(lambda packet: _routing(packet, error, sender=0xDEADBE0A)), "ver")

    assert "out of range" in next_block(result.stderr)


@pytest.mark.usefixtures("terminal")
def test_a_started_transfer_leads_to_its_status_the_receiver_and_the_way_out(
    run: Callable[..., Result],  # noqa: F811
    env: dict[str, str],
) -> None:
    result = run(_daemon(_reply(_SEED_OK)))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert next_commands(result.stderr) == [
        "mesh dm seed-status",
        "mesh dm ask deadbe02 ota --gateway deadbe0a --dry-run",
        f"mesh dm seed-stop deadbe01 {_VIA} --transmit",
    ]


def test_a_dry_run_leads_to_the_same_command_as_typed(
    runner: CliRunner,
    env: dict[str, str],
    nodes: Path,  # noqa: F811
) -> None:
    argv = ["dm", "ask", "!DEADBE01", "ver", "--gateway=3735928330", "--dry-run"]

    result = invoke(runner, argv, env)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert nodes.is_file()
    assert next_commands(result.stderr) == [
        "mesh dm ask '!DEADBE01' ver --gateway=3735928330 --transmit",
    ]
    assert "without a question" in next_block(result.stderr)


def test_a_refused_dry_run_has_no_hint(
    runner: CliRunner,
    env: dict[str, str],
    nodes: Path,  # noqa: F811
) -> None:
    argv = ["dm", "ask", "deadbe0a", "ver", "--gateway", "deadbe0a", "--dry-run"]

    result = invoke(runner, argv, env)

    assert result.exit_code == ExitCode.PROVISIONING
    assert nodes.is_file()
    assert next_block(result.stderr) == ""


@pytest.mark.parametrize(
    ("before", "after", "variables"),
    [
        ((), ("--json",), {}),
        (("--no-hints",), (), {}),
        ((), (), {"MESHPROVISION_NO_HINTS": "1"}),
    ],
)
@pytest.mark.parametrize("command", [("fleet", "list"), ("db", "verify")])
def test_the_block_can_be_switched_off_and_stdout_never_has_it(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    command: tuple[str, ...],
    before: tuple[str, ...],
    after: tuple[str, ...],
    variables: dict[str, str],
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", fleet="hills")])

    shown = invoke(runner, command, env)
    silent = invoke(runner, [*before, *command, *after], {**env, **variables})

    assert "Next:\n" in shown.stderr
    assert "Next:" not in shown.stdout
    assert "Next:" not in silent.output
    assert silent.exit_code == shown.exit_code
    if after:
        json.loads(silent.stdout)
    else:
        assert silent.stdout == shown.stdout
        assert silent.stderr == shown.stderr.partition("Next:\n")[0]


def test_zero_keeps_the_block(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", fleet="hills")])

    for value in ("0", ""):
        result = invoke(runner, ["fleet", "list"], {**env, "MESHPROVISION_NO_HINTS": value})
        assert "Next:\n" in result.stderr


def test_a_hint_carries_the_global_options_given(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path], tmp_path: Path
) -> None:
    database = seed_db(nodes=[NodeRecord(node_id="deadbe01", fleet="hills")])
    other = tmp_path / "my nodes.ods"
    other.write_bytes(database.read_bytes())

    result = invoke(runner, ["--db-path", str(other), "fleet", "list"], env)

    assert next_commands(result.stderr) == [f"mesh --db-path '{other}' fleet firmware"]


def test_stored_answers_lead_on_without_a_gateway_made_up(
    runner: CliRunner,
    env: dict[str, str],
    nodes: Path,  # noqa: F811
) -> None:
    assert nodes.is_file()
    nothing = invoke(runner, ["dm", "show", "deadbe01"], env)
    argv = ["dm", "import", "deadbe01", DmCommand.OTA.value, "-"]
    imported = invoke(runner, argv, env, input=_READY)
    shown = invoke(runner, ["dm", "show", "deadbe01"], env)

    assert next_commands(nothing.stderr)[0] == (
        "mesh dm ask deadbe01 ver --gateway <GATEWAY> --dry-run"
    )
    install = ["mesh dm install deadbe01 --gateway <GATEWAY> --dry-run"]
    assert next_commands(imported.stderr) == install
    assert next_commands(shown.stderr) == install


@pytest.mark.parametrize("argv", [(), ("--help",)])
def test_the_help_says_where_to_start(
    runner: CliRunner, env: dict[str, str], argv: tuple[str, ...]
) -> None:
    result = invoke(runner, argv, env)

    said = result.output
    for command in ("init", "template validate", "db verify", "provision --dry-run", "status"):
        assert f"  mesh {command} " in said.partition("Start here")[2]


@pytest.mark.usefixtures("terminal")
def test_a_transfer_nobody_confirmed_leads_to_asking_the_node(
    run: Callable[..., Result],  # noqa: F811
) -> None:
    result = run(_daemon(_reply("what?")))

    assert next_commands(result.stderr) == [
        f"mesh dm ask deadbe01 ota {_VIA} --transmit",
        "mesh dm seed-status",
    ]


@pytest.mark.usefixtures("terminal")
def test_a_receiving_gateway_is_not_asked_through_itself(
    run: Callable[..., Result],  # noqa: F811
) -> None:
    result = run(
        _daemon(_reply(_SEED_OK.replace("deadbe02", "deadbe0a"))),
        command=("seed", "deadbe01", "deadbe0a"),
        typed="GW0A\n",
    )

    assert result.exit_code == ExitCode.OK, result.stderr
    assert next_commands(result.stderr) == [
        "mesh dm seed-status",
        f"mesh dm seed-stop deadbe01 {_VIA} --transmit",
    ]


def test_a_build_that_was_just_recorded_leads_to_ota_and_an_unrecorded_one_does_not(
    runner: CliRunner,
    env: dict[str, str],
    seed_db: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _seed(seed_db, build_env="")
    _daemon(*(_reply(part) for part in _VER)).install(monkeypatch)
    argv = ["dm", "ask", "deadbe01", "ver", *_VIA.split(), "--transmit"]

    left_out = invoke(runner, [*argv, "--no-record"], env)
    (Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME).unlink()
    _daemon(*(_reply(part) for part in _VER)).install(monkeypatch)
    recorded = invoke(runner, argv, env)

    assert next_commands(left_out.stderr) == ["mesh dm record deadbe01"]
    assert next_commands(recorded.stderr) == [f"mesh dm ask deadbe01 ota {_VIA} --transmit"]


def test_an_imported_ota_answer_does_not_lead_to_record(
    runner: CliRunner,
    env: dict[str, str],
    nodes: Path,  # noqa: F811
    tmp_path: Path,
) -> None:
    assert nodes.is_file()
    pasted = tmp_path / "answer.txt"
    pasted.write_text(_READY, encoding="utf-8")

    result = invoke(runner, ["dm", "import", "deadbe01", "ota", str(pasted)], env)

    assert next_commands(result.stderr) == [
        "mesh dm install deadbe01 --gateway <GATEWAY> --dry-run"
    ]


_ASK_OTA = f"mesh dm ask deadbe01 ota {_VIA} --transmit"


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("switch", ["", "--json", "--no-hints"])
@pytest.mark.parametrize("text", [_SEED_OK, "what?"])
def test_the_way_on_after_a_seed_is_told_once(
    run: Callable[..., Result],  # noqa: F811
    switch: str,
    text: str,
) -> None:
    before = (switch,) if switch == "--no-hints" else ()
    after = (switch,) if switch == "--json" else ()

    said = run(_daemon(_reply(text)), *after, before=before).stderr

    # Without the block the sentence itself names what to ask.
    assert ("Next:" in said) is not switch.startswith("--")
    assert ("`mesh dm ask deadbe01 ota" in said) is bool(switch)
    stop = said.count("mesh dm seed-stop deadbe01")
    # One is in the question; an unconfirmed transfer is asked about first.
    assert stop == (2 if text == _SEED_OK else 1)


@pytest.mark.usefixtures("terminal")
@pytest.mark.parametrize("answers", ["what?", None, "nak"])
@pytest.mark.parametrize("command", ["seed", "seed-stop"])
def test_an_unclear_end_always_leads_to_asking_the_node(
    run: Callable[..., Result],  # noqa: F811
    command: str,
    answers: str | None,
) -> None:
    """A NAK that is not the gateway's own proves nothing: the command may have arrived."""
    error = mesh_pb2.Routing.Error.PKI_UNKNOWN_PUBKEY
    daemon = {
        "what?": _daemon(_reply("what?")),
        None: _daemon(),
        "nak": _daemon(lambda packet: _routing(packet, error, sender=_TARGET)),
    }[answers]
    words = ("seed", "deadbe01", "deadbe02") if command == "seed" else ("seed-stop", "deadbe01")

    result = run(daemon, command=words, typed="EX02\n" if command == "seed" else None)

    assert next_commands(result.stderr) == [_ASK_OTA, "mesh dm seed-status"]


@pytest.mark.parametrize("text", ["NO seed running", _STOPPED])
def test_a_confirmed_stop_is_a_clear_end(
    run: Callable[..., Result],  # noqa: F811
    text: str,
) -> None:
    daemon = _daemon(_reply(text))

    result = run(daemon, command=("seed-stop", "deadbe01"), typed=None)

    assert next_commands(result.stderr) == ["mesh dm seed-status"]


def test_options_ended_by_dashes_still_make_a_command(
    runner: CliRunner,
    env: dict[str, str],
    nodes: Path,  # noqa: F811
) -> None:
    assert nodes.is_file()
    argv = ["dm", "ask", "--gateway", "deadbe0a", "--dry-run", "--", "deadbe01", "ver"]

    result = invoke(runner, argv, env)

    assert next_commands(result.stderr) == [
        "mesh dm ask --gateway deadbe0a --transmit -- deadbe01 ver"
    ]


def test_a_receiver_that_runs_the_image_is_not_asked_again(
    runner: CliRunner,
    env: dict[str, str],
    nodes: Path,  # noqa: F811
) -> None:
    assert nodes.is_file()
    ask = "mesh dm ask deadbe02 ota --gateway <GATEWAY> --dry-run"
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(mode=0o700, exist_ok=True)
    note = SeedNote("!deadbe01", "!deadbe02", 1e9, "2.8.4.2612262108", finished_at=1.1e9)
    assert write_seeds(cache, (note,))

    def _hints() -> list[list[str]]:
        argvs = (["dm", "seed-status"], ["dm", "show", "deadbe01"])
        return [next_commands(invoke(runner, argv, env).stderr) for argv in argvs]

    invoke(runner, ["dm", "import", "deadbe01", "ota", "-"], env, input=_VERIFIED)
    before = _hints()
    installed = "OTA installed 2.8.4.2612262108 277/277 seed\n!seed duty 2.0%"
    invoke(runner, ["dm", "import", "deadbe02", "ota", "-"], env, input=installed)

    assert before == [[ask], [ask]]
    assert _hints() == [[], []]


@pytest.mark.usefixtures("terminal")
def test_an_answer_that_was_not_stored_still_names_what_to_ask(
    run: Callable[..., Result],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _full(*_: object, **__: object) -> None:
        raise CacheError("The disk is full.")

    monkeypatch.setattr("meshprovision.dm.store.ReplyStore.add", _full)

    result = run(_daemon(_reply(_SEED_OK)))

    assert result.exit_code != ExitCode.OK
    assert "Next:" not in result.stderr
    assert "`mesh dm ask deadbe01 ota" in result.stderr


def test_an_old_stored_answer_is_shown_with_its_age(
    runner: CliRunner,
    env: dict[str, str],
    nodes: Path,  # noqa: F811
) -> None:
    assert nodes.is_file()
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(mode=0o700, exist_ok=True)
    then = datetime.now(tz=UTC) - timedelta(days=9)
    store = ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then)
    store.add(NodeId.from_hex("deadbe01"), DmCommand.OTA, [_SENDING])

    result = invoke(runner, ["dm", "show", "deadbe01"], env)

    assert "9 days ago" in next_block(result.stderr)

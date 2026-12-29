"""``mesh dm ask ver --transmit --record``: what a reply states goes to the node's row."""

from __future__ import annotations

import json
import signal
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.db import locking, ods
from meshprovision.db.nodes import NodeRecord
from meshprovision.dm.store import ReplyStore
from meshprovision.errors import ExitCode
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.test_e2e_dm_transmit import (
    _OTHER_KEY,
    _VER,
    _daemon,
    _document,
    _interrupt,
    _journal,
    _packets,
    _reply,
    _short_waits,
    _stored,
    database,
)
from tests.unit.conftest import add_ods_sheet

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

    from tests.e2e.fake_daemon import FakeDaemon

pytestmark = pytest.mark.e2e

__all__ = ["_short_waits", "database"]  # fixtures

_FACTS = {
    "firmware_version": "2.8.4.2612262108",
    "build_env": "seeed_solar-tiny-router-gps",
    "bootloader_version": "2.6.3",
}


@pytest.fixture
def ask(
    runner: CliRunner,
    env: dict[str, str],
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Result]:
    def _run(
        daemon: FakeDaemon,
        *options: str,
        command: str = "ver",
        before: tuple[str, ...] = (),
        stdin: str | None = None,
    ) -> Result:
        daemon.install(monkeypatch)
        argv = [*before, "dm", "ask", "deadbe01", command, "--gateway", "deadbe0a"]
        return invoke(runner, [*argv, "--host", "192.0.2.1", *options], env, input=stdin)

    return _run


def _rows(path: Path) -> dict[str, dict[str, str]]:
    loaded = ods.load_database(path)
    return {row["node_id"]: NodeRecord.from_row(row).to_row() for row in loaded.nodes}


def _ver() -> FakeDaemon:
    return _daemon(*map(_reply, _VER))


def test_it_writes_the_facts_and_nothing_else(
    ask: Callable[..., Result],
    database: Path,
) -> None:
    before = _rows(database)
    keys = ods.load_database(database).keys
    daemon = _ver()

    result = ask(daemon, "--transmit", "--record", "--yes", "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert len(_packets(daemon)) == 1
    document = _document(result)
    assert document["recorded"] == _FACTS
    assert document["changed"] == ["build_env", "bootloader_version"]
    assert document["discarded_extra_content"] is None
    after = _rows(database)
    assert after["deadbe01"] == {**before["deadbe01"], **_FACTS, "lora_ota": "node"}
    assert after["deadbe0a"] == before["deadbe0a"]
    assert ods.load_database(database).keys == keys
    assert "bootloader_version: (empty) -> 2.6.3" in result.stderr


def test_without_record_nothing_is_written(
    ask: Callable[..., Result],
    database: Path,
) -> None:
    add_ods_sheet(database, "Inventory", [["antenna"]])  # only a save would lose it
    before = db_fingerprint(database)

    result = ask(_ver(), "--transmit", "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert db_fingerprint(database) == before
    document = _document(result)
    assert (document["recorded"], document["changed"]) == (None, [])


@pytest.mark.parametrize(
    "daemon",
    [
        lambda: _daemon(_reply("FW unknown")),
        lambda: _daemon(*(_reply(part, key=_OTHER_KEY) for part in _VER)),
        lambda: _daemon(*(_reply(part, sender=0xDEADBE99) for part in _VER)),
        lambda: _daemon(),
    ],
    ids=["unknown format", "another key", "another node", "no reply"],
)
def test_nothing_else_than_a_known_reply_of_that_node_is_recorded(
    ask: Callable[..., Result],
    database: Path,
    daemon: Callable[[], FakeDaemon],
) -> None:
    before = db_fingerprint(database)

    result = ask(daemon(), "--transmit", "--record", "--yes", "--json")

    assert db_fingerprint(database) == before
    document = _document(result)
    assert (document["recorded"], document["changed"]) == (None, [])
    assert ("Nothing recorded" in result.stderr) is (document["outcome"] == "reply")


@pytest.mark.parametrize(
    ("command", "options", "said"),
    [
        ("ver", ("--record", "--dry-run"), "--record needs --transmit"),
        ("ver", ("--record",), "needs --dry-run or --transmit"),
        ("ota", ("--record", "--transmit"), "--record needs a reply to ver"),
        ("ver", ("--transmit", "--yes"), "only apply with --record"),
        ("ver", ("--transmit", "--discard-extra-content"), "only apply with --record"),
    ],
)
def test_record_where_it_cannot_work_is_a_usage_error(
    ask: Callable[..., Result],
    env: dict[str, str],
    command: str,
    options: tuple[str, ...],
    said: str,
) -> None:
    daemon = _ver()

    result = ask(daemon, *options, command=command)

    assert result.exit_code == ExitCode.CONFIG
    assert said in " ".join(result.stderr.split())
    assert daemon.received == []
    assert _journal(env) == []


def test_a_question_nobody_can_answer_stops_it_before_sending(
    ask: Callable[..., Result], env: dict[str, str]
) -> None:
    daemon = _ver()

    result = ask(daemon, "--transmit", "--record")

    assert result.exit_code == ExitCode.PROVISIONING
    assert "--yes" in result.stderr
    assert daemon.received == []
    assert _journal(env) == []


def test_without_stderr_it_stops_before_sending(
    ask: Callable[..., Result], env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.cli.common.CliContext.stderr_closed", True)
    daemon = _ver()

    result = ask(daemon, "--transmit", "--record", before=("--interactive",))

    assert result.exit_code == ExitCode.PROVISIONING
    assert daemon.received == []
    assert _journal(env) == []


@pytest.mark.parametrize(
    ("answer", "exit_code", "changed"),
    [("y\n", ExitCode.OK, True), ("n\n", ExitCode.INTERRUPTED, False)],
)
@pytest.mark.parametrize("json_output", [False, True])
def test_it_asks_after_the_reply_is_shown_or_with_it(
    ask: Callable[..., Result],
    env: dict[str, str],
    database: Path,
    answer: str,
    exit_code: ExitCode,
    changed: bool,
    json_output: bool,
) -> None:
    before = db_fingerprint(database)
    options = ("--json",) if json_output else ()

    result = ask(
        _ver(), "--transmit", "--record", *options, before=("--interactive",), stdin=answer
    )

    assert result.exit_code == exit_code, result.stderr
    assert (db_fingerprint(database) != before) is changed
    assert len(_stored(env)) == 1
    if json_output:
        document = json.loads(result.stdout)
        assert document["parts"] == _VER
        assert bool(document["changed"]) is changed
    else:
        assert result.stderr.index("replied to !ver") < result.stderr.index("Record this")


def test_extra_content_stops_it_before_sending_unless_it_may_go(
    ask: Callable[..., Result],
    env: dict[str, str],
    database: Path,
) -> None:
    add_ods_sheet(database, "Inventory", [["antenna"]])
    daemon = _ver()
    argv = ("--transmit", "--record", "--yes", "--json")

    refused = ask(daemon, *argv)
    assert refused.exit_code == ExitCode.DB
    assert daemon.received == []
    assert _journal(env) == []

    accepted = ask(_ver(), *argv, "--discard-extra-content")
    assert accepted.exit_code == ExitCode.OK, accepted.stderr
    assert Path(_document(accepted)["discarded_extra_content"]["backup"]).is_file()


def test_a_database_another_run_holds_loses_no_reply(
    ask: Callable[..., Result],
    env: dict[str, str],
    database: Path,
) -> None:
    """The lock is taken only after the radio wait, so this shows up late."""
    env["MESHPROVISION_LOCK_TIMEOUT"] = "0.1"
    with locking.exclusive_lock(database, timeout=1):
        result = ask(_ver(), "--transmit", "--record", "--yes", "--json")

    assert result.exit_code == ExitCode.DB
    document = _document(result)
    assert (document["parts"], document["recorded"]) == (_VER, None)
    assert document["reply_id"] is not None
    assert [d["parts"] for d in _stored(env)] == [_VER]


def test_a_reply_that_cannot_be_stored_is_not_recorded(
    ask: Callable[..., Result],
    env: dict[str, str],
    database: Path,
) -> None:
    before = db_fingerprint(database)
    replies = Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies"
    replies.parent.mkdir(parents=True, mode=0o700)
    replies.parent.parent.chmod(0o700)
    replies.write_text("in the way")

    result = ask(_ver(), "--transmit", "--record", "--yes", "--json")

    assert result.exit_code == ExitCode.DATASOURCE
    assert _document(result)["parts"] == _VER
    assert db_fingerprint(database) == before


def test_an_interrupt_while_recording_leaves_the_row_and_the_reply(
    ask: Callable[..., Result],
    env: dict[str, str],
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = db_fingerprint(database)

    def _stop(*_: Any, **__: Any) -> None:
        _interrupt(signal.SIGTERM)

    monkeypatch.setattr("meshprovision.cli.common.CliContext.confirm", _stop)

    result = ask(_ver(), "--transmit", "--record", "--yes", "--json")

    assert result.exit_code == ExitCode.INTERRUPTED
    assert db_fingerprint(database) == before
    assert len(_stored(env)) == 1
    assert "is stored as deadbe01-" in " ".join(result.stderr.split())


def test_a_refused_command_records_nothing(
    ask: Callable[..., Result],
    database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = db_fingerprint(database)
    monkeypatch.setattr(ReplyStore, "add", lambda *_: pytest.fail("stored"))

    result = ask(_daemon(node_num=0xDEADBE02), "--transmit", "--record", "--yes", "--json")

    assert result.exit_code == ExitCode.PROVISIONING
    assert _document(result)["recorded"] is None
    assert db_fingerprint(database) == before

"""``mesh dm import``, ``show`` and ``fixture``: replies kept, read and passed on, all offline."""

from __future__ import annotations

import errno
import json
import os
import socket
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from meshprovision.db import ods
from meshprovision.db.nodes import NodeRecord
from meshprovision.dm.store import MAX_REPLY_SIZE
from meshprovision.errors import ExitCode
from tests.e2e.conftest import db_fingerprint, invoke
from tests.unit.conftest import add_ods_sheet

if TYPE_CHECKING:
    from collections.abc import Callable

    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_REPLIES = Path(__file__).parents[1] / "unit" / "dm_replies"
_WHEN = datetime(2026, 11, 2, 8, 30, tzinfo=UTC)
_VERSION = "2.8.4.2612262108"
_BUILD = "seeed_solar-tiny-router-gps"


def _reply(name: str) -> str:
    parts: list[str] = json.loads((_REPLIES / f"{name}.json").read_text(encoding="utf-8"))["parts"]
    return "\n".join(parts)


def _row(env: dict[str, str], node_id: str = "deadbe01") -> NodeRecord:
    loaded = ods.load_database(Path(env["MESHPROVISION_DB_PATH"]))
    return next(NodeRecord.from_row(row) for row in loaded.nodes if row["node_id"] == node_id)


def _replies_dir(env: dict[str, str]) -> Path:
    return Path(env["MESHPROVISION_CACHE_DIR"]) / "dm" / "replies"


@pytest.fixture
def mesh(
    runner: CliRunner, env: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Result]:
    def _no_socket(*_: object, **__: object) -> None:
        pytest.fail("a socket was opened")

    monkeypatch.setattr(socket, "socket", _no_socket)

    def _run(*argv: str, stdin: str | None = None) -> Result:
        return invoke(runner, ["dm", *argv], env, input=stdin)

    return _run


@pytest.fixture
def database(seed_db: Callable[..., Path]) -> Path:
    return seed_db(
        nodes=[
            NodeRecord(
                node_id="deadbe01",
                short_name="HILL",
                long_name="Example Hill",
                firmware_version="2.8.3.2611010000",
                bootloader_version="2.6.1",
                notes="kept",
                last_updated_ts=_WHEN,
            ),
            NodeRecord(node_id="deadbe02", archived_at=_WHEN),
        ]
    )


def _document(result: Result) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    return document


# --- import -----------------------------------------------------------------------


def test_import_from_a_file_then_show(
    mesh: Callable[..., Result], database: Path, tmp_path: Path
) -> None:
    before = db_fingerprint(database)
    path = tmp_path / "reply.txt"
    path.write_text(_reply("ver-1"), encoding="utf-8")

    imported = mesh("import", "deadbe01", "ver", str(path), "--json", "--no-record")
    shown = mesh("show", "!deadbe01", "--json")

    assert imported.exit_code == ExitCode.OK, imported.stderr
    document = _document(imported)
    assert sorted(document) == [
        "changed",
        "command",
        "discarded_extra_content",
        "id",
        "node_id",
        "not_recorded",
        "parsed",
        "recorded",
    ]
    assert document["parsed"]["parser"] == "ver/1"
    assert document["parsed"]["fields"]["build_env"] == _BUILD
    assert document["parsed"]["unparsed"] == []
    assert (document["recorded"], document["changed"]) == (None, [])
    assert shown.exit_code == ExitCode.OK
    listing = _document(shown)
    assert (listing["node_id"], listing["unusable"]) == ("deadbe01", 0)
    [reply] = listing["replies"]
    assert sorted(reply) == ["command", "id", "parsed", "parts", "stored_at"]
    assert reply["id"] == document["id"]
    assert reply["parts"] == [_reply("ver-1")]
    assert reply["parsed"] == document["parsed"]
    assert datetime.fromisoformat(reply["stored_at"]).tzinfo is not None
    assert db_fingerprint(database) == before


def test_import_from_stdin_needs_no_database_and_takes_the_command_as_typed(
    mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    Path(env["MESHPROVISION_DB_PATH"]).unlink()

    result = mesh("import", "cafe0001", "!OTA", "-", stdin=_reply("ota-1"))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert result.stdout == ""
    assert "Stored as cafe0001-" in result.stderr
    assert "ota/1" in result.stderr


def test_unknown_text_is_kept_and_is_no_error(mesh: Callable[..., Result]) -> None:
    text = "Hello, who is this?"

    imported = mesh("import", "deadbe01", "ver", "-", "--json", stdin=text)
    shown = mesh("show", "deadbe01")

    assert imported.exit_code == ExitCode.OK
    assert _document(imported)["parsed"] == {"parser": None, "fields": {}, "unparsed": [text]}
    assert shown.exit_code == ExitCode.OK
    assert text in shown.stderr
    assert "format not known" in shown.stderr


def test_control_characters_reach_neither_the_terminal_nor_a_line_of_their_own(
    mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    text = "\x1b[2Jhi\x9b\rwarning: forged\nup \u202e"

    mesh("import", "deadbe01", "ver", "-", stdin=text)
    shown = mesh("show", "deadbe01")
    as_json = mesh("show", "deadbe01", "--json")

    assert not {"\x1b", "\x9b", "\r", "\u202e"} & set(shown.stderr + as_json.stdout)
    assert not any(line.startswith("warning: forged") for line in shown.stderr.splitlines())
    assert _document(as_json)["replies"][0]["parts"] == [text]


def test_a_command_in_a_reply_is_shown_as_it_came(
    runner: CliRunner, env: dict[str, str], mesh: Callable[..., Result]
) -> None:
    """Our own hints gain this run's --db-path; a node's text must not."""
    mesh("import", "deadbe01", "ver", "-", stdin="try `mesh db verify`")

    argv = ["--db-path", env["MESHPROVISION_DB_PATH"], "dm", "show", "deadbe01"]
    shown = invoke(runner, argv, env)

    assert "try `mesh db verify`" in shown.stderr


def test_bytes_that_are_no_utf8_and_a_bom(mesh: Callable[..., Result], tmp_path: Path) -> None:
    path = tmp_path / "reply.txt"
    path.write_bytes(b"\xef\xbb\xbf!seed duty 2.0%\n\xff\xfe")

    result = mesh("import", "deadbe01", "ota", str(path), "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _document(result)["parsed"]["fields"] == {"seed_duty_percent": 2.0}
    assert _document(result)["parsed"]["unparsed"] == ["\udcff\udcfe"]


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b" \n", "empty"),
        (b"x" * (MAX_REPLY_SIZE + 1), "longer than"),
        # Fewer characters than the limit, but cut short by the read.
        ("\u00e9" * (MAX_REPLY_SIZE // 2 + 1), "longer than"),
        (None, "Cannot read"),
    ],
)
def test_a_file_that_is_no_reply_is_refused_and_nothing_stored(
    mesh: Callable[..., Result],
    env: dict[str, str],
    tmp_path: Path,
    content: bytes | str | None,
    message: str,
) -> None:
    path = tmp_path / "reply.txt"
    if content is not None:
        path.write_bytes(content.encode() if isinstance(content, str) else content)

    result = mesh("import", "deadbe01", "ver", str(path), "--json")

    assert result.exit_code == ExitCode.CONFIG
    assert message in result.stderr
    assert result.stdout == ""
    assert not _replies_dir(env).exists()


def test_a_closed_stdin_is_refused(
    mesh: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("meshprovision.cli.dm.sys", SimpleNamespace(stdin=None))

    result = mesh("import", "deadbe01", "ver", "-")

    assert result.exit_code == ExitCode.CONFIG
    assert "STDIN is closed" in result.stderr


def test_an_unknown_command_is_a_usage_error(mesh: Callable[..., Result]) -> None:
    result = mesh("import", "deadbe01", "reboot", "-", stdin="x")

    assert result.exit_code == ExitCode.CONFIG
    assert "reboot" in result.stderr


def test_a_cache_directory_others_can_write_is_refused(
    mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(parents=True, exist_ok=True)
    cache.chmod(0o777)

    assert mesh("import", "deadbe01", "ver", "-", stdin="x").exit_code == ExitCode.CONFIG
    assert mesh("show", "deadbe01").exit_code == ExitCode.CONFIG


# --- import, and what it records --------------------------------------------------------------


def test_record_writes_the_three_facts_and_nothing_else(
    mesh: Callable[..., Result], env: dict[str, str], database: Path
) -> None:
    before = _row(env)

    result = mesh(
        "import", "deadbe01", "ver", "-", "--record", "--yes", "--json", stdin=_reply("ver-1")
    )

    assert result.exit_code == ExitCode.OK, result.stderr
    facts = {
        "firmware_version": _VERSION,
        "build_env": _BUILD,
        "bootloader_version": "2.6.3",
    }
    assert _document(result)["recorded"] == facts
    assert sorted(_document(result)["changed"]) == sorted(facts)
    assert _row(env) == before.with_updates(**facts)
    assert _row(env).lora_ota == "node"


def test_what_a_reply_does_not_say_is_not_erased(
    mesh: Callable[..., Result], env: dict[str, str], database: Path
) -> None:
    text = f"FW {_VERSION} @b91ac37 {_BUILD}"

    result = mesh("import", "deadbe01", "ver", "-", "--record", "-y", stdin=text)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _row(env).firmware_version == _VERSION
    assert _row(env).bootloader_version == "2.6.1"


def test_every_change_is_one_line_and_a_step_back_is_flagged(
    mesh: Callable[..., Result], database: Path, env: dict[str, str]
) -> None:
    argv = ("import", "deadbe01", "ver", "-")

    first = mesh(*argv, stdin=_reply("ver-1"))
    second = mesh(*argv, stdin=_reply("ver-1").replace(_VERSION, "2.8.3.2611010000"))

    assert [line for line in first.stderr.splitlines() if line.startswith("recorded")] == [
        f"recorded: Example Hill (only observed) firmware 2.8.3.2611010000 -> {_VERSION}",
        f"recorded: Example Hill (only observed) build (empty) -> {_BUILD}",
        "recorded: Example Hill (only observed) bootloader 2.6.1 -> 2.6.3",
        "recorded: Example Hill (only observed) LoRaOTA (empty) -> node (follows from the build)",
    ]
    assert [line for line in second.stderr.splitlines() if line.startswith("recorded")] == [
        f"recorded: Example Hill (only observed) firmware {_VERSION} -> 2.8.3.2611010000 "
        "(older than before)"
    ]
    assert _row(env).firmware_version == "2.8.3.2611010000"


def test_recording_what_is_already_there_writes_nothing(
    mesh: Callable[..., Result], database: Path
) -> None:
    argv = ("import", "deadbe01", "ver", "-", "--record", "--json")
    mesh(*argv, "--yes", stdin=_reply("ver-1"))
    before = db_fingerprint(database)

    result = mesh(*argv, stdin=_reply("ver-1"))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _document(result)["changed"] == []
    assert _document(result)["recorded"]["firmware_version"] == _VERSION
    assert db_fingerprint(database) == before


def test_the_old_value_shown_before_recording_is_escaped(
    mesh: Callable[..., Result], seed_db: Callable[..., Path]
) -> None:
    seed_db(nodes=[NodeRecord(node_id="deadbe01", firmware_version="1\u202e2\nwarning: forged")])

    result = mesh("import", "deadbe01", "ver", "-", "--record", "-y", stdin=_reply("ver-1"))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "\\u202e" in result.stderr
    assert "\u202e" not in result.stderr
    assert "warning: forged" in result.stderr
    assert not any(line.startswith("warning: forged") for line in result.stderr.splitlines())


def test_record_of_a_reply_that_is_not_recognised_records_nothing(
    mesh: Callable[..., Result], database: Path
) -> None:
    before = db_fingerprint(database)

    result = mesh(
        "import", "deadbe01", "ver", "-", "--record", "--yes", "--json", stdin="FW unknown"
    )

    assert result.exit_code == ExitCode.OK
    assert _document(result)["recorded"] is None
    assert "not recorded (this is no ver reply in a format mesh knows)" in result.stderr
    assert db_fingerprint(database) == before


@pytest.mark.parametrize(
    ("node", "why", "code"),
    [
        ("cafe0001", "!cafe0001 is not in the database", "not_in_database"),
        ("deadbe02", "!deadbe02 is archived", "archived"),
    ],
)
def test_a_reply_without_an_active_row_is_stored_and_changes_nothing(
    mesh: Callable[..., Result], database: Path, node: str, why: str, code: str
) -> None:
    before = db_fingerprint(database)

    result = mesh("import", node, "ver", "-", "--json", stdin=_reply("ver-1"))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert (_document(result)["recorded"], _document(result)["not_recorded"]) == (None, code)
    assert f"not recorded ({why})" in result.stderr
    assert db_fingerprint(database) == before


def test_without_a_database_a_reply_is_stored(
    mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    Path(env["MESHPROVISION_DB_PATH"]).unlink(missing_ok=True)

    result = mesh("import", "deadbe01", "ver", "-", stdin=_reply("ver-1"))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "not recorded (there is no database)" in result.stderr
    assert not Path(env["MESHPROVISION_DB_PATH"]).exists()


@pytest.mark.parametrize(
    "argv",
    [
        ("directs", "-", "--record"),
        ("install", "-", "--discard-extra-content"),
        ("ver", "-", "--no-record", "--discard-extra-content"),
    ],
)
def test_options_that_do_not_apply_are_refused_before_anything(
    mesh: Callable[..., Result], env: dict[str, str], argv: tuple[str, ...]
) -> None:
    result = mesh("import", "deadbe01", *argv, stdin="x")

    assert result.exit_code == ExitCode.CONFIG
    assert not _replies_dir(env).exists()


def test_the_lock_is_taken_only_after_the_input_was_read(
    mesh: Callable[..., Result], database: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    order: list[str] = []
    path = tmp_path / "reply.txt"
    path.write_text(_reply("ver-1"), encoding="utf-8")
    real_open, real_lock = Path.open, ods.OdsDatabase.lock

    def _open(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == path:
            order.append("read")
        return real_open(self, *args, **kwargs)

    def _lock(self: ods.OdsDatabase, *, timeout: float | None = None) -> None:
        order.append("lock")
        real_lock(self, timeout=timeout)

    monkeypatch.setattr(Path, "open", _open)
    monkeypatch.setattr(ods.OdsDatabase, "lock", _lock)

    assert mesh("import", "deadbe01", "ver", str(path)).exit_code == 0
    assert order == ["read", "lock"]
    assert mesh("import", "deadbe01", "ver", str(path)).exit_code == 0
    assert order == ["read", "lock", "read"]  # nothing changes, so nothing is locked


def test_extra_content_is_discarded_only_with_the_flag(
    mesh: Callable[..., Result], database: Path
) -> None:
    add_ods_sheet(database, "Inventory", [["antenna"]])
    argv = ("import", "deadbe01", "ver", "-", "--json")

    kept = mesh(*argv, stdin=_reply("ver-1"))
    accepted = mesh(*argv, "--discard-extra-content", stdin=_reply("ver-1"))

    assert (kept.exit_code, _document(kept)["not_recorded"]) == (ExitCode.OK, "database_error")
    assert accepted.exit_code == ExitCode.OK, accepted.stderr
    assert Path(_document(accepted)["discarded_extra_content"]["backup"]).is_file()


def test_a_reply_read_in_part_is_left_to_the_operator(
    mesh: Callable[..., Result], env: dict[str, str], database: Path
) -> None:
    before = _row(env)

    imported = mesh("import", "deadbe01", "ver", "-", stdin="!ver\n" + _reply("ver-1"))

    assert _row(env) == before
    assert (
        "not recorded (mesh cannot read all of the reply); run `mesh dm record deadbe01`"
        in imported.stderr
    )
    assert mesh("record", "deadbe01").exit_code == ExitCode.OK
    assert _row(env).firmware_version == _VERSION


def test_an_ota_reply_of_a_node_without_a_build_is_only_a_remark(
    mesh: Callable[..., Result], database: Path
) -> None:
    before = db_fingerprint(database)

    result = mesh("import", "deadbe01", "ota", "-", stdin="OTA none")

    assert "note: Example Hill has LoRaOTA, as this reply shows, but no build" in result.stderr
    assert db_fingerprint(database) == before


# --- show -------------------------------------------------------------------------


def test_show_without_replies(mesh: Callable[..., Result], env: dict[str, str]) -> None:
    result = mesh("show", "deadbe01")

    assert result.exit_code == ExitCode.OK
    assert "No stored replies" in result.stderr
    assert _document(mesh("show", "deadbe01", "--json")) == {
        "node_id": "deadbe01",
        "replies": [],
        "unusable": 0,
    }
    assert not _replies_dir(env).exists()


def test_show_prints_what_was_read_and_the_raw_text(mesh: Callable[..., Result]) -> None:
    mesh("import", "deadbe01", "directs", "-", stdin=_reply("directs-1"))

    result = mesh("show", "deadbe01")

    assert result.stdout == ""
    assert "directs/1" in result.stderr
    lines = result.stderr.splitlines()
    assert "    pages_received: 1, 2" in lines
    assert "    neighbors: 8 listed" in lines
    assert "    !deadbe09 EX08 -0.8 30m" in lines


def test_show_prints_the_state_of_a_transfer(mesh: Callable[..., Result]) -> None:
    for name in ("ota-1-sending", "ota-1-ready"):
        mesh("import", "deadbe01", "ota", "-", stdin=_reply(name))

    result = mesh("show", "deadbe01")

    lines = result.stderr.splitlines()
    for line in ("seed_target: deadbe02", "seed_state: sending", "seed_done: 274"):
        assert f"    {line}" in lines
    for line in ("ota_state: ready", "node_phase: ready", "resumes_rx: 1", "keys_restored: 0"):
        assert f"    {line}" in lines
    assert "not read" not in result.stderr


def test_show_adds_no_blank_line_for_the_files_last_line_break(
    mesh: Callable[..., Result],
) -> None:
    mesh("import", "deadbe01", "ver", "-", stdin="one\r\n\r\ntwo\r\n")

    lines = mesh("show", "deadbe01").stderr.partition("Next:\n")[0].splitlines()

    assert lines[1:] == [
        "    one",
        "    ",
        "    two",
        "  format not known; the text is kept as it is",
    ]


def test_show_says_which_lines_it_could_not_read(mesh: Callable[..., Result]) -> None:
    text = f"FW {_VERSION} @b91ac37 {_BUILD}\nboots 3"

    mesh("import", "deadbe01", "ver", "-", stdin=text)

    assert "not read: boots 3" in mesh("show", "deadbe01").stderr


def test_show_warns_of_a_damaged_file(mesh: Callable[..., Result], env: dict[str, str]) -> None:
    mesh("import", "deadbe01", "ver", "-", stdin="x")
    [path] = _replies_dir(env).iterdir()
    path.write_text("not json")

    result = mesh("show", "deadbe01")

    assert result.exit_code == ExitCode.OK
    assert "1 stored reply file" in result.stderr


# --- fixture ----------------------------------------------------------------------


def _stored(mesh: Callable[..., Result], command: str, text: str) -> str:
    reply_id: str = _document(mesh("import", "deadbe01", command, "-", "--json", stdin=text))["id"]
    return reply_id


def test_fixture_writes_a_private_file_without_ids_or_names(
    mesh: Callable[..., Result], database: Path, tmp_path: Path
) -> None:
    text = "DIR 1/1 n=1\n!0a1b2c3d ZOE 14.3 4m\nfrom HILL (Example Hill) !deadbe01 3735928322"
    reply_id = _stored(mesh, "directs", text)
    out = tmp_path / "fixture.json"
    before = db_fingerprint(database)

    result = mesh("fixture", reply_id, "--out", str(out))

    assert result.exit_code == ExitCode.OK, result.stderr
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "version": 1,
        "command": "directs",
        "parser": "directs/1",
        "parts": ["DIR 1/1 n=1\n!deadbe02 N01 14.3 4m\nN02 N03 (N04) !deadbe01 3735928323"],
    }
    assert out.stat().st_mode & 0o777 == 0o600
    assert result.stdout == ""
    assert "    !deadbe02 N01 14.3 4m" in result.stderr.splitlines()
    assert "Read it before you share it" in result.stderr
    assert "keys" in result.stderr
    assert reply_id not in out.read_text(encoding="utf-8")
    assert db_fingerprint(database) == before


def test_fixture_never_replaces_a_file(
    mesh: Callable[..., Result], database: Path, tmp_path: Path
) -> None:
    reply_id = _stored(mesh, "ver", "x")
    out = tmp_path / "mine.json"
    out.write_text("mine")

    result = mesh("fixture", reply_id, "--out", str(out))

    assert result.exit_code == ExitCode.CONFIG
    assert "already exists" in result.stderr
    assert out.read_text() == "mine"


def test_fixture_that_cannot_be_written(
    mesh: Callable[..., Result], database: Path, tmp_path: Path
) -> None:
    reply_id = _stored(mesh, "ver", "x")

    result = mesh("fixture", reply_id, "--out", str(tmp_path / "missing" / "x.json"))

    assert result.exit_code == ExitCode.CONFIG
    assert "Cannot write" in result.stderr


def test_a_fixture_written_in_part_is_removed(
    mesh: Callable[..., Result],
    database: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reply_id = _stored(mesh, "ver", "x")
    out = tmp_path / "x.json"

    def _full(fd: int, *_: object, **__: object) -> None:
        os.close(fd)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("meshprovision.cli.dm.os.fdopen", _full)
    result = mesh("fixture", reply_id, "--out", str(out))

    assert result.exit_code == ExitCode.CONFIG
    assert "No space left" in result.stderr
    assert not out.exists()


def test_fixture_of_an_unknown_reply(
    mesh: Callable[..., Result], database: Path, tmp_path: Path
) -> None:
    out = tmp_path / "x.json"

    result = mesh("fixture", "../x", "--out", str(out))

    assert result.exit_code == ExitCode.CONFIG
    assert "mesh dm show" in result.stderr
    assert not out.exists()


def test_fixture_needs_the_names_so_it_needs_the_database(
    mesh: Callable[..., Result], env: dict[str, str], tmp_path: Path
) -> None:
    reply_id = _stored(mesh, "ver", "from HILL")
    Path(env["MESHPROVISION_DB_PATH"]).unlink()
    out = tmp_path / "x.json"

    result = mesh("fixture", reply_id, "--out", str(out))

    assert result.exit_code == ExitCode.DB
    assert not out.exists()

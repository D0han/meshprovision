"""What an answer to ``!ota`` writes to the database, by each command that stores or reads one."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

from meshprovision.cli import dm_record, recording
from meshprovision.db import locking, ods
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import ExitCode
from meshprovision.learn.journal import JOURNAL_FILENAME
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import db_fingerprint, invoke
from tests.e2e.fake_daemon import FakeDaemon, text_packet
from tests.e2e.test_e2e_dm_transmit import _daemon, _document, _reply, _seed, _short_waits

if TYPE_CHECKING:
    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

__all__ = ["_short_waits"]  # a fixture

_OLD: Final = "2.8.3.2611010000"
_MID: Final = "2.8.4.2612262108"
_NEW: Final = "2.8.4.2612281054"
_BUILD: Final = "rak4631-tiny-router"
_BEFORE_NEW: Final = datetime(2026, 12, 27, tzinfo=UTC)
"""Before ``_NEW`` was built, on any day the tests run."""
_KEY: Final = bytes(range(1, 33))
_OTA: Final = f"OTA installed {_NEW} 277/277 seed\n!seed duty 2.0%"
_LINE: Final = f"recorded: Hilltop firmware {_OLD} -> {_NEW}"


@pytest.fixture
def seed(seed_db: Callable[..., Path]) -> Callable[..., Path]:
    def _seed(*, has_key: bool = True, **changes: Any) -> Path:
        row = {
            "node_id": "deadbe01",
            "long_name": "Hilltop",
            "firmware_version": _OLD,
            "build_env": _BUILD,
            "management": ManagementMode.TEMPLATE,
            "last_updated_ts": _BEFORE_NEW,
        }
        key = KeyRecord(
            key_ref=ref_for("deadbe01", KeyType.ADMIN_PUBLIC),
            owner_node_id="deadbe01",
            key_type=KeyType.ADMIN_PUBLIC,
            key_value=base64.b64encode(_KEY).decode("ascii"),
        )
        return seed_db(nodes=[NodeRecord(**{**row, **changes})], keys=[key] if has_key else [])

    return _seed


@pytest.fixture
def mesh(runner: CliRunner, env: dict[str, str]) -> Callable[..., Result]:
    return lambda *argv, stdin=None: invoke(runner, [*argv], env, input=stdin)


@pytest.fixture
def listen(mesh: Callable[..., Result], monkeypatch: pytest.MonkeyPatch) -> Callable[..., Result]:
    def _run(text: str, *options: str, key: bytes = _KEY) -> Result:
        FakeDaemon(packets=lambda: [text_packet(text, key=key)]).install(monkeypatch)
        argv = ("dm", "listen", "--gateway", "deadbe0a", "--host", "192.0.2.1", "--for", "1s")
        return mesh(*argv, *options)

    return _run


def _store(env: dict[str, str], command: DmCommand, text: str, *, hours: float) -> str:
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    then = datetime.now(tz=UTC) - timedelta(hours=hours)
    store = ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then)
    return store.add(NodeId.from_hex("deadbe01"), command, [text]).id


def _row(path: Path) -> NodeRecord:
    [row] = [row for row in ods.load_database(path).nodes if row["node_id"] == "deadbe01"]
    return NodeRecord.from_row(row)


def _learned(mesh: Callable[..., Result], *options: str) -> Any:
    result = mesh("db", "learned", "--json", *options)
    assert result.exit_code == ExitCode.OK, result.output
    return json.loads(result.stdout)["differs" if options else "recorded"]


# --- listen and import ------------------------------------------------------------


def test_listening_records_the_version_of_an_installed_image(
    seed: Callable[..., Path], listen: Callable[..., Result], mesh: Callable[..., Result]
) -> None:
    path = seed()
    before = _row(path)

    result = listen(_OTA)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert _LINE in result.stderr.splitlines()
    assert _row(path) == before.with_updates(firmware_version=_NEW)
    [entry] = _learned(mesh)
    assert (entry["column"], entry["after"], entry["source"]) == (
        "firmware_version",
        _NEW,
        "ota reply",
    )
    assert "(ota reply " in mesh("db", "learned").stderr


@pytest.mark.parametrize(
    ("row", "text", "options", "said"),
    [
        ({}, _OTA.replace("installed", "ready"), (), None),
        ({}, _OTA.replace("277/277", "276/277"), (), None),
        ({}, "OTA seed !deadbe02 verified 277/277", (), None),
        ({}, "OK installing, rebooting in a few seconds", (), None),
        ({}, _OTA, ("--no-record",), None),
        ({"firmware_version": "2.8.5.2612290000"}, _OTA, (), "an answer to ver tells"),
        ({"has_key": False}, _OTA, (), "no key shows that Hilltop sent it"),
        ({"archived_at": datetime(2026, 1, 1, tzinfo=UTC)}, _OTA, (), "Hilltop is archived"),
    ],
)
def test_what_listening_leaves_alone(
    seed: Callable[..., Path],
    listen: Callable[..., Result],
    row: dict[str, Any],
    text: str,
    options: tuple[str, ...],
    said: str | None,
) -> None:
    before = db_fingerprint(path := seed(**row))

    result = listen(text, *options)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "Stored 1 reply(s)" in result.stderr
    assert db_fingerprint(path) == before
    assert ("not recorded (" in result.stderr) is (said is not None)
    assert said is None or said in result.stderr


def test_a_reply_under_another_key_is_not_even_stored(
    seed: Callable[..., Path], listen: Callable[..., Result]
) -> None:
    before = db_fingerprint(path := seed())

    result = listen(_OTA, key=bytes(range(2, 34)))

    assert "Stored 0 reply(s)" in result.stderr
    assert db_fingerprint(path) == before


def test_import_takes_the_options_for_an_ota_reply(
    seed: Callable[..., Path], mesh: Callable[..., Result]
) -> None:
    path = seed()

    result = mesh("dm", "import", "deadbe01", "ota", "-", "--record", "--json", stdin=_OTA)

    document = json.loads(result.stdout)
    assert document["recorded"] == {"firmware_version": _NEW}
    assert (document["changed"], document["not_recorded"]) == (["firmware_version"], None)
    assert _row(path).firmware_version == _NEW


def test_a_busy_database_is_said_and_record_does_it_later(
    seed: Callable[..., Path], mesh: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed()
    monkeypatch.setattr(recording, "LOCK_SECONDS", 0.1)

    with locking.exclusive_lock(path, timeout=1):
        result = mesh("dm", "import", "deadbe01", "ota", "-", stdin=_OTA)

    assert result.exit_code == ExitCode.OK
    assert "not recorded (database busy); run `mesh dm record deadbe01`" in result.stderr
    assert _LINE in mesh("dm", "record", "deadbe01").stderr.splitlines()
    assert _row(path).firmware_version == _NEW


# --- a build that is not on record ------------------------------------------------


def test_an_answer_that_contradicts_the_recorded_build_is_only_reported(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    before = db_fingerprint(path := seed(build_env="rak4631"))

    first = mesh("dm", "import", "deadbe01", "ota", "-", stdin="OTA none")
    mesh("dm", "import", "deadbe01", "ota", "-", stdin="OTA none")

    assert "but the build recorded for it, rak4631, has none" in first.stderr
    assert db_fingerprint(path) == before
    journal = (Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME).read_text("utf-8")
    assert len(journal.splitlines()) == 1  # not again for the second answer
    [entry] = _learned(mesh, "--differs")
    assert (entry["column"], entry["before"], entry["after"], entry["reason"]) == (
        "lora_ota",
        "none",
        "node or hub",
        None,
    )
    assert "LoRaOTA: the database has none, but node or hub was seen (ota reply " in (
        mesh("db", "learned", "--differs").stderr
    )

    mesh("dm", "import", "deadbe01", "ver", "-", stdin=f"FW {_NEW} @b91ac37 {_BUILD}")

    assert _learned(mesh, "--differs") == []


@pytest.mark.parametrize(
    ("row", "text"),
    [
        ({}, "OTA none"),  # the build has it
        ({"build_env": "rak4631-ota-hub"}, "OTA none"),
        ({"build_env": "rak4631"}, "NO seed running"),
        ({"build_env": "rak4631", "has_key": False}, "OTA none"),
        (
            {"build_env": "rak4631", "archived_at": datetime(2026, 1, 1, tzinfo=UTC)},
            "OTA none",
        ),
    ],
)
def test_nothing_is_said_of_loraota_without_reason_or_proof(
    seed: Callable[..., Path],
    listen: Callable[..., Result],
    mesh: Callable[..., Result],
    row: dict[str, Any],
    text: str,
) -> None:
    seed(**row)

    assert "has LoRaOTA" not in listen(text).stderr
    assert _learned(mesh, "--differs") == []


def test_a_reply_read_in_part_says_nothing_of_loraota(
    seed: Callable[..., Path], mesh: Callable[..., Result]
) -> None:
    seed(build_env="rak4631")

    result = mesh("dm", "import", "deadbe01", "ota", "-", stdin="OTA none\nBAT 87%")

    assert "read as ota/1" in result.stderr
    assert "has LoRaOTA" not in result.stderr
    assert _learned(mesh, "--differs") == []


def test_a_key_replaced_meanwhile_proves_nothing(
    seed: Callable[..., Path], listen: Callable[..., Result], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key the packet was checked with is the one from when listening began."""
    before = db_fingerprint(path := seed(build_env="rak4631"))
    real = dm_record.record_reply
    monkeypatch.setattr(
        "meshprovision.cli.dm_listen.record_reply",
        lambda *args, **more: real(*args, **{**more, "sender_key": bytes(range(2, 34))}),
    )

    result = listen(_OTA)

    assert "has LoRaOTA" not in result.stderr
    assert "it came under another key than the one recorded for Hilltop" in result.stderr
    assert db_fingerprint(path) == before


def test_the_result_of_a_transfer_shows_loraota_too(
    seed: Callable[..., Path], listen: Callable[..., Result]
) -> None:
    seed(build_env="")

    result = listen("OTA seed !deadbe02 verified 277/277")

    assert "note: Hilltop has LoRaOTA, as this reply shows, but no build" in result.stderr


# --- record and show --------------------------------------------------------------


def test_record_puts_the_newest_of_each_reply_together(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    path = seed(build_env="rak4631")
    _store(env, DmCommand.VER, f"FW {_MID} @b91ac37 {_BUILD}", hours=3)
    _store(env, DmCommand.OTA, _OTA.replace("installed", "ready"), hours=2.5)
    newest = _store(env, DmCommand.OTA, _OTA, hours=2)
    _store(env, DmCommand.OTA, "OTA rx 2.8.5.2612290000 5/277", hours=1)
    before = db_fingerprint(path)

    shown = mesh("dm", "show", "deadbe01")
    dry = mesh("dm", "record", "deadbe01", "--dry-run", "--json")

    assert f"not in the database: Hilltop firmware {_OLD} -> {_NEW} (ota reply " in shown.stderr
    assert f"not in the database: Hilltop build rak4631 -> {_BUILD} (reply " in shown.stderr
    assert "`mesh dm record deadbe01` writes that." in shown.stderr
    assert f"would {_LINE.replace('recorded', 'record')}" in dry.stderr.splitlines()
    document = json.loads(dry.stdout)
    assert document["id"] == newest
    assert document["stated"] == {"firmware_version": _NEW, "build_env": _BUILD}
    assert sorted(document["changed"]) == ["build_env", "firmware_version"]
    assert db_fingerprint(path) == before

    assert mesh("dm", "record", "deadbe01").exit_code == ExitCode.OK

    assert (_row(path).firmware_version, _row(path).build_env) == (_NEW, _BUILD)
    assert {entry["source"] for entry in _learned(mesh)} == {"reply", "ota reply"}
    assert "The database has what Hilltop answered" in mesh("dm", "show", "deadbe01").stderr
    assert "The database already has" in mesh("dm", "record", "deadbe01").stderr


def test_record_refuses_an_image_that_may_not_run(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    before = db_fingerprint(path := seed(firmware_version="2.8.5.2612290000"))
    _store(env, DmCommand.OTA, _OTA, hours=1)

    result = mesh("dm", "record", "deadbe01")

    assert result.exit_code == ExitCode.CONFIG
    assert "Not recorded: Hilltop calls the image it holds installed" in result.stderr
    assert "left aside: Hilltop calls the image" in mesh("dm", "show", "deadbe01").stderr
    assert db_fingerprint(path) == before


@pytest.mark.parametrize("state", ["missing", "broken", "archived"])
def test_show_does_not_need_the_database(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str], state: str
) -> None:
    path = seed(archived_at=datetime(2026, 1, 1, tzinfo=UTC) if state == "archived" else None)
    if state == "missing":
        path.unlink()
    elif state == "broken":
        path.write_bytes(b"no spreadsheet")
    _store(env, DmCommand.OTA, _OTA, hours=1)

    result = mesh("dm", "show", "deadbe01")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert f"ota_version: {_NEW}" in result.stderr
    assert "database" not in result.stderr


def test_next_offers_the_reply_until_it_is_recorded(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    seed()
    _store(env, DmCommand.OTA, _OTA, hours=1)

    assert "mesh dm record deadbe01" in mesh("next", "--all").output
    mesh("dm", "record", "deadbe01")
    assert "mesh dm record" not in mesh("next", "--all").output


# --- ask --------------------------------------------------------------------------


@pytest.fixture
def database(seed_db: Callable[..., Path]) -> Path:
    return _seed(seed_db, updated=_BEFORE_NEW)


@pytest.fixture
def ask(
    mesh: Callable[..., Result], database: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., Result]:
    def _run(text: str, *options: str) -> Result:
        _daemon(_reply(text)).install(monkeypatch)
        argv = ("dm", "ask", "deadbe01", "ota", "--gateway", "deadbe0a", "--host", "192.0.2.1")
        return mesh(*argv, "--transmit", *options)

    return _run


def test_asking_records_the_version_and_does_not_advise_to_ask_ver(
    ask: Callable[..., Result], database: Path
) -> None:
    result = ask(_OTA)

    assert result.exit_code == ExitCode.OK, result.stderr
    assert f"recorded: !deadbe01 firmware {_MID} -> {_NEW}" in result.stderr.splitlines()
    assert _row(database).firmware_version == _NEW
    assert "deadbe01 ver" not in result.stderr


def test_asking_with_json_says_what_was_recorded(ask: Callable[..., Result]) -> None:
    document = _document(ask(_OTA, "--json"))

    assert document["recorded"] == {"firmware_version": _NEW}


def test_without_recording_the_hint_names_the_offline_command(
    ask: Callable[..., Result], database: Path
) -> None:
    result = ask(_OTA, "--no-record")

    assert _row(database).firmware_version == _MID
    assert "mesh dm record deadbe01" in result.stderr
    assert "deadbe01 ver" not in result.stderr


def test_without_recording_an_older_image_still_leads_to_ver(ask: Callable[..., Result]) -> None:
    result = ask(_OTA.replace(_NEW, _OLD), "--no-record")

    assert "mesh dm ask deadbe01 ver" in result.stderr
    assert "mesh dm record" not in result.stderr


@pytest.mark.parametrize("is_left_over", [False, True])
def test_an_image_that_may_not_run_leads_to_ver_once(
    ask: Callable[..., Result], database: Path, env: dict[str, str], is_left_over: bool
) -> None:
    image = _OLD
    if is_left_over:
        image = _NEW
        text = f"FW {_MID} @b91ac37 {_BUILD}\nOTA installed {_NEW} 277/277 seed"
        _store(env, DmCommand.VER, text, hours=5)

    result = ask(_OTA.replace(_NEW, image))

    assert _row(database).firmware_version == _MID
    assert "not recorded (" in result.stderr
    assert ("mesh dm ask deadbe01 ver" in result.stderr) is not is_left_over


@pytest.mark.parametrize(
    ("command", "text"),
    [(DmCommand.VER, f"FW {_NEW} @b91ac37 {_BUILD}"), (DmCommand.OTA, _OTA)],
)
def test_a_reply_older_than_a_row_that_says_the_same_is_no_error(
    seed: Callable[..., Path],
    mesh: Callable[..., Result],
    env: dict[str, str],
    command: DmCommand,
    text: str,
) -> None:
    updated = datetime.now(tz=UTC) - timedelta(days=3)
    before = db_fingerprint(path := seed(firmware_version=_NEW, last_updated_ts=updated))
    _store(env, command, text, hours=100)

    result = mesh("dm", "record", "deadbe01", "--json")

    assert result.exit_code == ExitCode.OK, result.stderr
    assert "The database already has what Hilltop answered" in result.stderr
    document = json.loads(result.stdout)
    assert (document["stated"]["firmware_version"], document["changed"]) == (_NEW, [])
    assert db_fingerprint(path) == before


# --- an image that may not run ----------------------------------------------------


def _import(mesh: Callable[..., Result], text: str = _OTA, *options: str) -> Result:
    result = mesh("dm", "import", "deadbe01", "ota", "-", *options, stdin=text)
    assert result.exit_code == ExitCode.OK, result.stderr
    return result


def test_a_version_read_after_the_image_was_built_stays_until_the_node_tells(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    """The image came once by radio; the node was flashed over USB since, and read."""
    just_read = datetime.now(tz=UTC) - timedelta(minutes=30)
    before = db_fingerprint(path := seed(last_updated_ts=just_read))

    first = _import(mesh)
    _import(mesh)

    assert "nothing shows that it was installed after the other version was seen" in first.stderr
    assert db_fingerprint(path) == before
    journal = (Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME).read_text("utf-8")
    assert len(journal.splitlines()) == 1  # not again for the second answer
    [entry] = _learned(mesh, "--differs")
    assert (entry["before"], entry["after"], entry["source"], entry["reason"]) == (
        _OLD,
        _NEW,
        "ota reply",
        "image_in_doubt",
    )
    listed = mesh("db", "learned", "--differs").stderr
    assert "holds that image as installed, which does not show what runs" in listed
    assert f"holds {_NEW} as installed" in mesh("next", "--all").output

    mesh("dm", "import", "deadbe01", "ver", "-", stdin=f"FW {_OLD} @b91ac37 {_BUILD}")

    assert _learned(mesh, "--differs") == []
    assert "as installed" not in mesh("next", "--all").output
    assert "had that image installed already" in _import(mesh).stderr
    assert _learned(mesh, "--differs") == []
    assert _row(path).firmware_version == _OLD


@pytest.mark.parametrize("state", ["rx", "verify", "ready"])
def test_an_image_seen_on_its_way_since_is_recorded(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str], state: str
) -> None:
    path = seed(last_updated_ts=datetime.now(tz=UTC) - timedelta(hours=3))
    _store(env, DmCommand.OTA, _OTA.replace("installed", state), hours=1)

    assert _LINE in _import(mesh).stderr.splitlines()
    assert _row(path).firmware_version == _NEW


def test_record_lists_the_image_it_leaves_aside(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    path = seed(last_updated_ts=datetime.now(tz=UTC) - timedelta(hours=9), build_env="")
    _store(env, DmCommand.VER, f"FW {_MID} @b91ac37 {_BUILD}", hours=3)
    _store(env, DmCommand.OTA, _OTA, hours=2)

    mesh("dm", "record", "deadbe01", "--dry-run")
    assert not (Path(env["MESHPROVISION_CACHE_DIR"]) / JOURNAL_FILENAME).exists()
    result = mesh("dm", "record", "deadbe01")

    assert "left aside: Hilltop calls the image" in result.stderr
    assert _row(path).firmware_version == _MID
    [entry] = _learned(mesh, "--differs")
    assert (entry["before"], entry["after"]) == (_MID, _NEW)


def test_a_refused_record_lists_the_image_too(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    seed(last_updated_ts=datetime.now(tz=UTC) - timedelta(hours=9))
    _store(env, DmCommand.OTA, _OTA, hours=2)

    assert mesh("dm", "record", "deadbe01", "--dry-run").exit_code == ExitCode.CONFIG
    assert _learned(mesh, "--differs") == []
    assert mesh("dm", "record", "deadbe01").exit_code == ExitCode.CONFIG
    assert [entry["after"] for entry in _learned(mesh, "--differs")] == [_NEW]


def test_record_ends_the_doubt_by_a_ver_reply_that_was_left_out(
    seed: Callable[..., Path], mesh: Callable[..., Result]
) -> None:
    seed(last_updated_ts=datetime.now(tz=UTC) - timedelta(hours=9))
    _import(mesh)
    said = f"FW {_OLD} @b91ac37 {_BUILD}"
    mesh("dm", "import", "deadbe01", "ver", "-", "--no-record", stdin=said)
    assert len(_learned(mesh, "--differs")) == 1

    assert mesh("dm", "record", "deadbe01").exit_code == ExitCode.OK

    assert _learned(mesh, "--differs") == []


def test_the_images_of_a_hub_say_nothing_of_its_version(
    seed: Callable[..., Path], mesh: Callable[..., Result], env: dict[str, str]
) -> None:
    before = db_fingerprint(path := seed(build_env="rak4631-ota-hub"))

    document = json.loads(_import(mesh, _OTA, "--json").stdout)

    assert (document["recorded"], document["not_recorded"]) == (None, "hub_image")
    result = mesh("dm", "record", "deadbe01")
    assert result.exit_code == ExitCode.CONFIG
    assert "is a hub, which holds images for other boards" in result.stderr
    assert db_fingerprint(path) == before
    assert _learned(mesh, "--differs") == []


@pytest.mark.parametrize("case", ["in_doubt", "left_over", "other_unrecorded"])
def test_without_recording_no_hint_names_a_record_that_would_refuse(
    ask: Callable[..., Result],
    mesh: Callable[..., Result],
    env: dict[str, str],
    case: str,
) -> None:
    more = f"\nOTA installed {_NEW} 277/277 seed" if case == "left_over" else ""
    runs = _OLD if case == "other_unrecorded" else _MID  # not what the database has
    _store(env, DmCommand.VER, f"FW {runs} @b91ac37 {_BUILD}{more}", hours=5)

    result = ask(_OTA, "--no-record")

    assert "mesh dm record" not in result.stderr
    assert ("mesh dm ask deadbe01 ver" in result.stderr) is (case != "left_over")
    assert _learned(mesh, "--differs") == []  # it writes nothing at all


@pytest.mark.parametrize("is_doubted", [False, True])
def test_import_without_recording_names_record_only_when_it_would_write(
    seed: Callable[..., Path], mesh: Callable[..., Result], is_doubted: bool
) -> None:
    seed(last_updated_ts=datetime.now(tz=UTC) if is_doubted else _BEFORE_NEW)

    result = _import(mesh, _OTA, "--no-record")

    assert ("mesh dm record deadbe01" in result.stderr) is not is_doubted

"""What ``mesh status``, ``health`` and ``network`` write to the database from their sources."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

from meshprovision.cli import recording
from meshprovision.cli import status as status_module
from meshprovision.crypto.redact import fingerprint
from meshprovision.db import backups, locking, ods
from meshprovision.db.keys import KeyRecord
from meshprovision.db.nodes import NodeRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.learn.decide import Trust
from meshprovision.learn.journal import Entry, EntryKind, append_entries, database_name
from meshprovision.nodeid import NodeId
from tests.e2e.conftest import db_fingerprint, invoke
from tests.unit.conftest import add_ods_sheet

if TYPE_CHECKING:
    import respx
    from click.testing import CliRunner, Result

pytestmark = pytest.mark.e2e

_OLD: Final = "2.8.3.2611010000"
_NEW: Final = "2.8.4.2612281054"
_KEY: Final = bytes(range(1, 33))
_HOUR: Final = 3600


@pytest.fixture
def seed(seed_db: Callable[..., Path]) -> Callable[..., Path]:
    def _seed(*others: NodeRecord, **changes: Any) -> Path:
        row = {
            "node_id": "deadbe01",
            "short_name": "Hill",
            "long_name": "Hilltop",
            "firmware_version": _OLD,
            "role": "ROUTER",
            "management": ManagementMode.TEMPLATE,
            "last_updated_ts": datetime.now(tz=UTC) - timedelta(days=3),
            "notes": "kept",
        }
        key = KeyRecord(
            key_ref=ref_for("deadbe01", KeyType.ADMIN_PUBLIC),
            owner_node_id="deadbe01",
            key_type=KeyType.ADMIN_PUBLIC,
            key_value=base64.b64encode(_KEY).decode("ascii"),
        )
        return seed_db(nodes=[NodeRecord(**{**row, **changes}), *others], keys=[key])

    return _seed


def _said(**changes: object) -> dict[str, object]:
    now = int(time.time())
    fields: dict[str, object] = {
        "shortName": "Hill",
        "longName": "Hilltop",
        "fwVersion": _NEW,
        "hwModel": "RAK4631",
        "role": "ROUTER",
        "seenBy": {"gw1": now - 60},
        "lastMapReport": now - _HOUR,
    }
    return {**fields, **changes}


@pytest.fixture
def run(
    runner: CliRunner, env: dict[str, str], mock_sources: Callable[..., respx.MockRouter]
) -> Callable[..., Result]:
    def _run(
        *argv: str, said: Mapping[str, object] | None = None, more: Mapping[str, str] | None = None
    ) -> Result:
        nodes = {"deadbe01": _said() if said is None else said}
        with mock_sources(nodes=nodes):
            return invoke(runner, ["--no-cache", *argv], {**env, **(more or {})})

    return _run


def _note(env: dict[str, str], path: Path, version: str, at: datetime) -> None:
    """Note in the journal that a website's version was recorded."""
    entry = Entry(
        EntryKind.RECORDED,
        datetime.now(tz=UTC),
        database_name(path),
        "deadbe01",
        "Hilltop",
        "firmware_version",
        _OLD,
        version,
        "loranet",
        Trust.AGGREGATOR,
        at,
    )
    assert append_entries(Path(env["MESHPROVISION_CACHE_DIR"]), [entry])


def _row(path: Path, node: str = "deadbe01") -> NodeRecord:
    [row] = [row for row in ods.load_database(path).nodes if row["node_id"] == node]
    return NodeRecord.from_row(row)


def _recorded(result: Result) -> list[str]:
    return [line for line in result.stderr.splitlines() if line.startswith("recorded:")]


def _learned(runner: CliRunner, env: dict[str, str], *options: str) -> Any:
    result = invoke(runner, ["db", "learned", "--json", *options], env)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


@pytest.mark.parametrize("command", ["status", "health"])
def test_a_newer_version_updates_the_row(
    command: str, run: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()
    updated = _row(path).last_updated_ts

    result = run(command)

    assert result.exit_code == 0, result.output
    assert [line.split(" (loranet ")[0] for line in _recorded(result)] == [
        f"recorded: Hilltop firmware {_OLD} -> {_NEW}",
        "recorded: Hilltop hardware (empty) -> RAK4631",
    ]
    assert result.stderr.count("mesh db learned") == 1
    row = _row(path)
    assert (row.firmware_version, row.hw_model, row.main_chipset) == (_NEW, "RAK4631", "nRF52840")
    assert (row.last_updated_ts, row.notes, row.long_name) == (updated, "kept", "Hilltop")

    again = db_fingerprint(path)
    result = run(command)
    assert _recorded(result) == []
    assert "Next:" not in result.stderr
    assert db_fingerprint(path) == again


@pytest.mark.parametrize("view", ["relays", "graph"])
def test_a_network_view_records_what_it_got_of_our_nodes(
    view: str, runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    from tests.e2e.test_e2e_network import _Lorastats, _run, _seed
    from tests.unit import network_fixtures as mini

    _seed(seed_db)
    decimal = NodeId.from_hex(mini.OURS_ONE).decimal
    source = _Lorastats(loranet={decimal: _said()})

    result, _ = _run(runner, env, [view, "--region", "PL", "--json"], source)

    document = json.loads(result.stdout)
    assert len(source.loranet) == 1
    assert ("firmware_version", "", _NEW) in [
        (entry["column"], entry["before"], entry["after"]) for entry in document["recorded"]
    ]
    assert _row(Path(env["MESHPROVISION_DB_PATH"]), mini.OURS_ONE).firmware_version == _NEW


def test_a_network_view_without_fetching_records_nothing(
    runner: CliRunner, env: dict[str, str], seed_db: Callable[..., Path]
) -> None:
    from tests.e2e.test_e2e_network import _Lorastats, _run, _seed
    from tests.unit import network_fixtures as mini

    _seed(seed_db)
    source = _Lorastats(loranet={NodeId.from_hex(mini.OURS_ONE).decimal: _said()})
    _run(runner, env, ["relays", "--region", "PL", "--no-record"], source)
    before = db_fingerprint(Path(env["MESHPROVISION_DB_PATH"]))

    result, _ = _run(runner, env, ["relays", "--region", "PL", "--no-fetch", "--json"], source)

    document = json.loads(result.stdout)
    assert (document["recorded"], document["differs"]) == ([], None)
    assert db_fingerprint(Path(env["MESHPROVISION_DB_PATH"])) == before


def test_json_gains_three_keys_and_keeps_the_others(
    run: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    seed()
    before = json.loads(run("status", "--json", "--no-record").stdout)
    result = run("status", "--json")
    document = json.loads(result.stdout)

    assert list(document) == list(before)
    assert list(document)[-3:] == ["recorded", "not_recorded", "differs"]
    assert document["nodes"][0].keys() == before["nodes"][0].keys()
    assert (before["recorded"], before["not_recorded"], before["differs"]) == (
        [],
        "turned_off",
        None,
    )
    assert (document["not_recorded"], document["differs"]) == (None, [])
    first = document["recorded"][0]
    assert first.pop("observed_at").endswith("Z")
    assert first == {
        "node_id": "deadbe01",
        "column": "firmware_version",
        "before": _OLD,
        "after": _NEW,
        "is_older": False,
        "source": "loranet",
    }
    assert "Next:" not in result.stderr


@pytest.mark.parametrize(
    ("options", "more", "is_written"),
    [
        (("--no-record",), {}, False),
        ((), {"MESHPROVISION_NO_AUTO_RECORD": "1"}, False),
        (("--record",), {"MESHPROVISION_NO_AUTO_RECORD": "1"}, True),
    ],
)
@pytest.mark.parametrize("command", ["status", "health"])
def test_it_can_be_turned_off(
    command: str,
    options: tuple[str, ...],
    more: dict[str, str],
    is_written: bool,
    run: Callable[..., Result],
    seed: Callable[..., Path],
    env: dict[str, str],
) -> None:
    path = seed()

    result = run(command, *options, said=_said(longName="Other"), more=more)

    assert result.exit_code == 0
    assert (_row(path).firmware_version == _NEW) is is_written
    assert bool(_recorded(result)) is is_written
    assert (Path(env["MESHPROVISION_CACHE_DIR"]) / "learn").exists() is is_written


def test_health_without_fetching_records_nothing(
    run: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()
    before = db_fingerprint(path)

    document = json.loads(run("health", "--no-fetch", "--json").stdout)

    assert (document["recorded"], document["differs"]) == ([], None)
    assert db_fingerprint(path) == before


@pytest.mark.parametrize("command", ["status", "health"])
def test_a_busy_database_does_not_fail_the_command(
    command: str,
    run: Callable[..., Result],
    seed: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = seed()
    monkeypatch.setattr(recording, "LOCK_SECONDS", 0.1)
    with locking.exclusive_lock(path):
        result = run(command)
        as_json = json.loads(run(command, "--json").stdout)

    assert result.exit_code == 0
    assert result.stderr.count("not recorded (database busy)") == 1
    assert (as_json["recorded"], as_json["not_recorded"]) == ([], "database_busy")
    assert _row(path).firmware_version == _OLD


def test_a_database_that_cannot_be_saved_does_not_fail_the_command(
    run: Callable[..., Result], seed: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed()
    add_ods_sheet(path, "Mine", [["x"]])
    before = db_fingerprint(path)

    result = run("status")

    assert result.exit_code == 0
    assert "not recorded (" in result.stderr
    assert db_fingerprint(path) == before


def test_a_database_that_breaks_after_the_report_does_not_fail_the_command(
    run: Callable[..., Result], seed: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed()
    collect = status_module.run_status

    def _then_break(*args: Any, **more: Any) -> Any:
        report = collect(*args, **more)
        path.write_bytes(b"no database")
        return report

    monkeypatch.setattr(status_module, "run_status", _then_break)

    result = run("status")

    assert result.exit_code == 0
    assert "Hill" in result.stdout
    assert "not recorded (" in result.stderr


@pytest.mark.parametrize("report_age", [_HOUR, 60])
def test_a_correction_stays_until_the_website_says_something_else(
    run: Callable[..., Result],
    seed: Callable[..., Path],
    runner: CliRunner,
    env: dict[str, str],
    report_age: int,
) -> None:
    """The row and the website agreed first, so nothing was recorded that could tell."""
    report = int(time.time()) - _HOUR
    path = seed(firmware_version=_NEW, hw_model="RAK4631")
    assert _recorded(run("status", said=_said(lastMapReport=report))) == []
    seed(firmware_version="2.8.5.2612290000", hw_model="HELTEC_V3")
    before = db_fingerprint(path)

    again = _said(lastMapReport=report + _HOUR - report_age)
    document = json.loads(run("status", "--json", said=again).stdout)

    assert document["recorded"] == []
    assert {entry["column"]: entry["reason"] for entry in document["differs"]} == {
        "firmware_version": "changed_since",
        "hw_model": "model_is_recorded",
    }
    assert db_fingerprint(path) == before
    shown = invoke(runner, ["db", "learned", "--differs"], env).stderr
    assert "was changed since" in shown
    assert "never replaces a recorded model" in shown

    news = _said(fwVersion="2.8.6.2612291000", lastMapReport=int(time.time()) - 30)
    run("status", said=news)
    assert _row(path).firmware_version == "2.8.6.2612291000"


def test_a_correction_of_a_recorded_value_stays_with_a_newer_report(
    run: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()
    run("status")
    assert _row(path).firmware_version == _NEW
    seed(hw_model="")

    run("status", said=_said(lastMapReport=int(time.time()) - 60))

    assert (_row(path).firmware_version, _row(path).hw_model) == (_OLD, "")


def test_the_hardware_drift_of_health_stays(
    run: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed(hw_model="HELTEC_V3")

    for _ in range(2):
        [node] = json.loads(run("health", "--json").stdout)["nodes"]
        assert [drift["field"] for drift in node["drift"]] == ["hw_model"]
    assert _row(path).hw_model == "HELTEC_V3"


def test_a_file_open_in_libreoffice_is_left_alone(
    run: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()
    marker = path.parent / f".~lock.{path.name}#"
    marker.write_text("")
    before = db_fingerprint(path)

    result = run("status")
    document = json.loads(run("status", "--json").stdout)

    assert result.exit_code == 0
    assert result.stderr.count("not recorded (open in LibreOffice)") == 1
    assert (document["recorded"], document["not_recorded"]) == ([], "database_open")
    assert db_fingerprint(path) == before

    marker.unlink()
    run("status")
    assert _row(path).firmware_version == _NEW


def test_a_report_another_run_recorded_meanwhile_is_not_undone(
    run: Callable[..., Result],
    seed: Callable[..., Path],
    env: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = seed()
    lock = ods.OdsDatabase.lock
    newer = "2.8.5.2612290000"

    def _recorded_meanwhile(self: ods.OdsDatabase, *, timeout: float | None = None) -> None:
        monkeypatch.setattr(ods.OdsDatabase, "lock", lock)
        seed(firmware_version=newer)
        now = datetime.now(tz=UTC)
        _note(env, path, newer, now - timedelta(minutes=5))
        lock(self, timeout=timeout)

    monkeypatch.setattr(ods.OdsDatabase, "lock", _recorded_meanwhile)

    result = run("status")

    assert result.exit_code == 0
    assert not any("firmware" in line for line in _recorded(result))
    assert _row(path).firmware_version == newer


def test_a_website_clock_that_is_ahead_does_not_hold_back_the_node(
    run: Callable[..., Result], seed: Callable[..., Path], runner: CliRunner, env: dict[str, str]
) -> None:
    path = seed()
    run("status", said=_said(lastMapReport=int(time.time()) + 240))
    assert _row(path).firmware_version == _NEW
    ReplyStore(Path(env["MESHPROVISION_CACHE_DIR"]) / REPLIES_DIRNAME).add(
        NodeId.from_hex("deadbe01"),
        DmCommand.VER,
        ("FW 2.8.5.2612290000 @b91ac37 rak4631-tiny-router",),
    )

    assert invoke(runner, ["dm", "record", "deadbe01"], env).exit_code == 0

    assert _row(path).firmware_version == "2.8.5.2612290000"


def test_an_imported_reply_is_not_older_than_a_later_recorded_version(
    seed: Callable[..., Path], runner: CliRunner, env: dict[str, str], tmp_path: Path
) -> None:
    path = seed()
    Path(env["MESHPROVISION_CACHE_DIR"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    _note(env, path, _NEW, datetime.now(tz=UTC) + timedelta(hours=1))
    reply = tmp_path / "reply.txt"
    reply.write_text("FW 2.8.5.2612290000 @b91ac37 rak4631-tiny-router")

    assert invoke(runner, ["dm", "import", "deadbe01", "ver", str(reply)], env).exit_code == 0

    row = _row(path)
    assert (row.firmware_version, row.build_env) == (_OLD, "rak4631-tiny-router")


def test_the_row_is_judged_again_under_the_lock(
    run: Callable[..., Result], seed: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed()
    lock = ods.OdsDatabase.lock

    def _changed_meanwhile(self: ods.OdsDatabase, *, timeout: float | None = None) -> None:
        monkeypatch.setattr(ods.OdsDatabase, "lock", lock)
        seed(last_updated_ts=datetime.now(tz=UTC), firmware_version="2.8.5")
        lock(self, timeout=timeout)

    monkeypatch.setattr(ods.OdsDatabase, "lock", _changed_meanwhile)

    result = run("status")

    assert result.exit_code == 0
    assert _recorded(result) == []
    assert _row(path).firmware_version == "2.8.5"


def test_an_answer_of_the_node_counts_more_than_an_older_map_report(
    run: Callable[..., Result],
    seed: Callable[..., Path],
    runner: CliRunner,
    env: dict[str, str],
) -> None:
    """The node was heard a minute ago; its version is from the map report an hour ago."""
    path = seed(firmware_version=_NEW)
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    ReplyStore(cache / REPLIES_DIRNAME).add(
        NodeId.from_hex("deadbe01"), DmCommand.VER, (f"FW {_NEW} @b91ac37 rak4631-tiny-router",)
    )

    result = run("status", said=_said(fwVersion=_OLD))

    assert not any("firmware" in line for line in _recorded(result))
    assert _row(path).firmware_version == _NEW
    [held] = _learned(runner, env, "--differs")["differs"]
    assert (held["before"], held["after"], held["reason"]) == (_NEW, _OLD, "direct_is_newer")
    following = invoke(runner, ["next", "--all"], env)
    assert (
        f"loranet has firmware_version {_OLD} for deadbe01" in following.stdout + following.stderr
    )
    # What a website said is not ended by another answer of the node.
    said = f"FW {_NEW} @b91ac37 rak4631-tiny-router"
    invoke(runner, ["dm", "import", "deadbe01", "ver", "-"], env, input=said)
    assert _learned(runner, env, "--differs")["differs"] == [held]


def _store_image(env: dict[str, str]) -> None:
    """Store an answer from an hour ago that calls the newer image installed."""
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    then = datetime.now(tz=UTC) - timedelta(hours=1)
    ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then).add(
        NodeId.from_hex("deadbe01"), DmCommand.OTA, (f"OTA installed {_NEW} 277/277 seed",)
    )


@pytest.mark.parametrize("version", [_OLD, _NEW])
def test_an_image_that_may_not_run_leaves_the_websites_their_say(
    run: Callable[..., Result],
    seed: Callable[..., Path],
    runner: CliRunner,
    env: dict[str, str],
    version: str,
) -> None:
    now = int(time.time())
    path = seed(last_updated_ts=datetime.now(tz=UTC) - timedelta(hours=5), hw_model="RAK4631")
    run("status", said=_said(fwVersion=_OLD, lastMapReport=now - 4 * _HOUR))  # agrees
    _store_image(env)
    assert invoke(runner, ["dm", "record", "deadbe01"], env).exit_code != 0
    assert _row(path).firmware_version == _OLD

    # An older report settles nothing; a later one does.
    run("status", said=_said(fwVersion=_OLD, lastMapReport=now - 2 * _HOUR))
    [held] = _learned(runner, env, "--differs")["differs"]
    assert (held["source"], held["reason"]) == ("ota reply", "image_in_doubt")
    assert "as installed" in invoke(runner, ["next", "--all"], env).output
    run("status", said=_said(fwVersion=version, lastMapReport=now - 60))

    assert _row(path).firmware_version == version
    assert _learned(runner, env, "--differs") == {"differs": []}
    assert "as installed" not in invoke(runner, ["next", "--all"], env).output


def test_a_version_a_website_recorded_since_dates_the_cell(
    run: Callable[..., Result], seed: Callable[..., Path], runner: CliRunner, env: dict[str, str]
) -> None:
    """The row is from before the image was built, the version in it from after that."""
    recorded = "2.8.4.2612262108"
    path = seed(firmware_version=recorded, last_updated_ts=datetime(2026, 12, 27, tzinfo=UTC))
    _store_image(env)
    _note(env, path, recorded, datetime.now(tz=UTC) - timedelta(hours=2))

    assert invoke(runner, ["dm", "record", "deadbe01"], env).exit_code != 0
    assert _row(path).firmware_version == recorded

    # Nor does the image keep out what was seen later than the cell and before the answer.
    run("status", said=_said(fwVersion=_OLD, lastMapReport=int(time.time()) - 90 * 60))
    assert _row(path).firmware_version == _OLD


def test_a_node_heard_with_another_key_is_not_believed(
    run: Callable[..., Result],
    seed: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from meshprovision.cli import learning

    path = seed()
    heard = time.time() - _HOUR
    monkeypatch.setattr(learning, "heard_with_other_key", lambda *_a, **_k: {"deadbe01": heard})

    document = json.loads(run("status", "--json").stdout)

    assert document["recorded"] == []
    assert {entry["reason"] for entry in document["differs"]} == {"wrong_key"}
    assert _row(path).firmware_version == _OLD


def test_another_key_from_before_the_row_was_updated_does_not_matter(
    run: Callable[..., Result], seed: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    from meshprovision.cli import learning

    path = seed()
    heard = time.time() - 4 * 24 * _HOUR
    monkeypatch.setattr(learning, "heard_with_other_key", lambda *_a, **_k: {"deadbe01": heard})

    run("status")

    assert _row(path).firmware_version == _NEW


def test_an_older_version_is_recorded_and_flagged(
    run: Callable[..., Result], seed: Callable[..., Path], runner: CliRunner, env: dict[str, str]
) -> None:
    path = seed(firmware_version=_NEW, hw_model="RAK4631")

    [line] = _recorded(run("status", said=_said(fwVersion=_OLD)))

    assert line.endswith("(older than before)")
    assert _row(path).firmware_version == _OLD
    assert "(older than before)" in invoke(runner, ["db", "learned"], env).stderr


def test_an_archived_or_unknown_node_is_left_alone(
    run: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed(archived_at=datetime.now(tz=UTC))
    before = db_fingerprint(path)

    for node in ("deadbe01", "deadbe02"):
        assert _recorded(run("status", "--node", node, "--no-fail-on-offline")) == []

    assert db_fingerprint(path) == before


def test_other_names_are_reported_and_never_written(
    run: Callable[..., Result], seed: Callable[..., Path], runner: CliRunner, env: dict[str, str]
) -> None:
    path = seed(firmware_version=_NEW, hw_model="RAK4631")
    before = db_fingerprint(path)
    renamed = _said(longName="Hill 2", role="CLIENT")
    line = "1 node differs from loranet: see `mesh db learned --differs`"

    text = run("status", said=renamed)
    document = json.loads(run("status", "--json", said=renamed).stdout)

    assert line in text.stderr
    assert [
        (e["column"], e["recorded"], e["observed"], e["reason"]) for e in document["differs"]
    ] == [
        ("long_name", "Hilltop", "Hill 2", None),
        ("role", "ROUTER", "CLIENT", None),
    ]
    assert db_fingerprint(path) == before
    # Noted once, however often it is seen.
    journal = Path(env["MESHPROVISION_CACHE_DIR"]) / "learn" / "learned.jsonl"
    assert journal.read_text().count("\n") == 2
    assert [e["column"] for e in _learned(runner, env, "--differs")["differs"]] == [
        "long_name",
        "role",
    ]
    assert _learned(runner, env) == {"recorded": []}

    # Settled in the database, then at the source.
    seed(firmware_version=_NEW, hw_model="RAK4631", role="CLIENT")
    assert [e["column"] for e in _learned(runner, env, "--differs")["differs"]] == ["long_name"]
    assert line not in run("status", said=_said(role="CLIENT")).stderr
    assert _learned(runner, env, "--differs") == {"differs": []}


def test_watching_records_once_and_says_a_difference_once(
    run: Callable[..., Result], seed: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed()
    saves: list[int] = []
    save = ods.OdsDatabase.save

    def _count(self: ods.OdsDatabase, *args: Any, **more: Any) -> Any:
        saves.append(1)
        return save(self, *args, **more)

    monkeypatch.setattr(ods.OdsDatabase, "save", _count)
    polls: list[float] = []

    def _sleep(seconds: float) -> None:
        polls.append(seconds)
        if len(polls) == 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(time, "sleep", _sleep)

    result = run("status", "--watch", "--interval", "1", said=_said(longName="Hill 2"))

    assert result.exit_code == 0
    assert (len(saves), len(_recorded(result))) == (1, 2)
    assert result.stderr.count("1 node differs") == 1
    assert _row(path).firmware_version == _NEW


def test_the_journal_is_shown_offline_and_by_date(
    run: Callable[..., Result], seed: Callable[..., Path], runner: CliRunner, env: dict[str, str]
) -> None:
    path = seed()
    empty = invoke(runner, ["db", "learned"], env)
    assert "mesh changed nothing by itself" in empty.stderr
    run("status")
    before = db_fingerprint(path)

    text = invoke(runner, ["db", "learned"], env)

    assert text.exit_code == 0
    assert f"Hilltop (deadbe01) firmware {_OLD} -> {_NEW} (loranet " in text.stderr
    today = datetime.now().astimezone()
    assert (
        len(
            _learned(runner, env, "--since", f"{today - timedelta(hours=1):%Y-%m-%dT%H:%M}")[
                "recorded"
            ]
        )
        == 2
    )
    tomorrow = f"{today + timedelta(days=1):%Y-%m-%d}"
    assert _learned(runner, env, "--since", tomorrow) == {"recorded": []}
    assert invoke(runner, ["db", "learned", "--since", "monday"], env).exit_code == 2
    assert db_fingerprint(path) == before
    # The plain list needs no database that loads.
    path.write_bytes(b"no database")
    assert len(_learned(runner, env)["recorded"]) == 2
    assert invoke(runner, ["db", "learned", "--differs"], env).exit_code == 4


def test_the_journal_holds_no_key(
    run: Callable[..., Result], seed: Callable[..., Path], env: dict[str, str]
) -> None:
    seed()
    run("status")

    text = (Path(env["MESHPROVISION_CACHE_DIR"]) / "learn" / "learned.jsonl").read_text()

    assert base64.b64encode(_KEY).decode() not in text
    assert fingerprint(_KEY) not in text
    assert _KEY.hex() not in text


def test_a_reply_recorded_by_hand_is_in_the_journal_and_yields_to_a_later_report(
    run: Callable[..., Result], seed: Callable[..., Path], runner: CliRunner, env: dict[str, str]
) -> None:
    path = seed()
    cache = Path(env["MESHPROVISION_CACHE_DIR"])
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    then = datetime.now(tz=UTC) - timedelta(hours=5)
    ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then).add(
        NodeId.from_hex("deadbe01"),
        DmCommand.VER,
        ("FW 2.8.2.2610010000 @b91ac37 rak4631-tiny-router",),
    )
    assert invoke(runner, ["dm", "record", "deadbe01"], env).exit_code == 0
    entry = _learned(runner, env)["recorded"][0]
    assert (entry["source"], entry["after"]) == ("reply", "2.8.2.2610010000")

    run("status")
    assert _row(path).firmware_version == _NEW

    # The reply is older than what loranet had since: it is not offered or taken again.
    following = invoke(runner, ["next", "--all"], env)
    assert "dm record" not in following.stdout + following.stderr
    assert _recorded(invoke(runner, ["dm", "record", "deadbe01"], env)) == []
    assert _row(path).firmware_version == _NEW


def test_a_backup_of_the_file_is_kept(
    run: Callable[..., Result], seed: Callable[..., Path]
) -> None:
    path = seed()

    run("status")

    [copy] = backups.list_backups(path)
    assert _row(copy.path).firmware_version == _OLD

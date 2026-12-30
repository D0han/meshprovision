"""``mesh next``: what it lists at each stage of a setup, and that it changes nothing.

The clock stands still at ``_NOW``, so the ages in the output are exact. Every command it
names is parsed by the real program, and those of ``mesh dm`` are run as named: none may be
refused.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shlex
import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import pytest

from meshprovision.db.keys import KeyRecord
from meshprovision.db.schema import KeyType, ManagementMode, ref_for
from meshprovision.dm.airtime import write_journal
from meshprovision.dm.installs import write_installs
from meshprovision.dm.parse import DmCommand
from meshprovision.dm.seeds import SEEDS_FILENAME, write_seeds
from meshprovision.dm.store import REPLIES_DIRNAME, ReplyStore
from meshprovision.errors import ExitCode
from meshprovision.health.history import NodeHistory
from meshprovision.health.store import HISTORY_DIRNAME, HistoryStore
from meshprovision.learn.asked import Asked, note_asked
from meshprovision.learn.decide import Trust
from meshprovision.learn.journal import Entry, EntryKind, append_entries, database_name
from meshprovision.learn.looked import note_look
from meshprovision.nodeid import NodeId
from meshprovision.remote.dm_plan import AirtimeCharge
from meshprovision.remote.plan_types import InstallNote, SeedNote
from tests.e2e.conftest import invoke
from tests.e2e.test_e2e_dm_seed import _node
from tests.hint_lines import nodes_meant, require_runnable

if TYPE_CHECKING:
    from click.testing import CliRunner

pytestmark = pytest.mark.e2e

_OLD: Final = "2.8.4.2612010000"
_NEW: Final = "2.8.4.2612262108"
_NOW: Final = datetime(2026, 12, 29, 14, tzinfo=UTC)
_HOUR: Final = 3600.0
_VIA: Final = "--gateway deadbe0a --dry-run"
_VER: Final = json.loads(
    (Path(__file__).parents[1] / "unit" / "dm_replies" / "ver-1.json").read_text(encoding="utf-8")
)["parts"]


def _ago(hours: float) -> float:
    return _NOW.timestamp() - hours * _HOUR


@pytest.fixture(autouse=True)
def _still(monkeypatch: pytest.MonkeyPatch) -> None:
    for module in ("todo", "dm_ask"):
        monkeypatch.setattr(f"meshprovision.cli.{module}.time.time", _NOW.timestamp)


@pytest.fixture(autouse=True)
def _no_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    def _refuse(*_: object, **__: object) -> None:
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(socket.socket, "connect", _refuse)


@pytest.fixture
def cache(env: dict[str, str]) -> Path:
    path = Path(env["MESHPROVISION_CACHE_DIR"])
    path.mkdir(mode=0o700, exist_ok=True)
    return path


@pytest.fixture(autouse=True)
def _probed(cache: Path, db_path: Path) -> None:
    """Every node was asked before, or the list would end with ``mesh probe`` in each test."""
    for number in (*range(1, 11), 0xA):
        node = f"deadbe{number:02x}"
        then = _NOW - timedelta(days=3)
        assert note_asked(cache, Asked("deadbe0a", node, then, True, True, database_name(db_path)))


def _keys(*node_ids: str) -> list[KeyRecord]:
    return [
        KeyRecord(
            key_ref=ref_for(node_id, KeyType.ADMIN_PUBLIC),
            owner_node_id=node_id,
            key_type=KeyType.ADMIN_PUBLIC,
            key_value=base64.b64encode(sha256(node_id.encode()).digest()).decode("ascii"),
        )
        for node_id in node_ids
    ]


@pytest.fixture
def fleet(seed_db: Callable[..., Path]) -> Callable[..., Path]:
    """Two nodes with LoRaOTA, the second behind, and a gateway that is an admin of both."""

    def _seed(first: dict[str, Any] | None = None, second: dict[str, Any] | None = None) -> Path:
        third = {"firmware_version": "2.8.4", "build_env": "rak4631", "authorized_admin_keys": ()}
        rows = [
            _node("deadbe01", "EX01", **(first or {})),
            _node("deadbe02", "EX02", **{"firmware_version": _OLD, **(second or {})}),
            _node("deadbe0a", "GW0A", **third),
        ]
        return seed_db(nodes=rows, keys=_keys("deadbe01", "deadbe02", "deadbe0a"))

    return _seed


@pytest.fixture
def answer(cache: Path) -> Callable[..., None]:
    def _add(node: str, hours: float, *parts: str, command: DmCommand = DmCommand.OTA) -> None:
        then = _NOW - timedelta(hours=hours)
        ReplyStore(cache / REPLIES_DIRNAME, clock=lambda: then).add(
            NodeId.from_hex(node), command, parts
        )

    return _add


def _note(cache: Path, hours: float, **more: Any) -> None:
    note = SeedNote("!deadbe01", "!deadbe02", _ago(hours), _NEW, confirmed=True, **more)
    assert write_seeds(cache, (note,))


def _sends(done: int, state: str = "sending") -> str:
    return f"OTA installed {_NEW} 277/277 seed\nseed !deadbe02 {state} {done}/277"


def _ready(done: int = 277) -> str:
    return f"OTA ready {_NEW} {done}/277 seed\n!seed duty 2.0%"


def _tree(*roots: Path) -> dict[str, tuple[int, int, bytes]]:
    return {
        str(path): (
            path.stat().st_mtime_ns,
            path.stat().st_mode,
            path.read_bytes() if path.is_file() else b"",
        )
        for root in roots
        for path in (root, *root.rglob("*"))
    }


class Page:
    """One run of ``mesh next``, in both forms."""

    def __init__(self, runner: CliRunner, env: dict[str, str], *options: str) -> None:
        """Run it, and check what holds for every run."""
        # The test may run in the directory of its files, so everything is looked at.
        here = Path.cwd()
        for name in ("DB_PATH", "TEMPLATE_PATH", "CACHE_DIR"):
            assert Path(env[f"MESHPROVISION_{name}"]).is_relative_to(here)
        before = _tree(here)
        text = invoke(runner, ["next", *options], env)
        data = invoke(runner, ["next", "--json", *options], env)
        assert _tree(here) == before
        assert text.stdout == ""
        assert text.exit_code == data.exit_code
        assert "Next:" not in text.stderr + data.stderr
        self.code = text.exit_code
        self.text = text.stderr
        self.document: dict[str, Any] = json.loads(data.stdout)
        self.items: list[dict[str, Any]] = self.document["items"]
        self.commands = [item["command"] for item in self.items]
        self.kinds = [item["kind"] for item in self.items]
        listed = [line.strip() for line in self.text.splitlines() if line.startswith("      ")]
        named = [command for command in self.commands if command][: len(listed)]
        assert len(listed) == len(named)
        database = Path(env["MESHPROVISION_DB_PATH"])
        for line, command in zip(listed, named, strict=True):
            # The text may name a node by its short name; it is the node of the document.
            assert nodes_meant(line, database) == nodes_meant(command, database)
            assert len(shlex.split(line)) == len(shlex.split(command))
        self.listed = listed
        for command in filter(None, self.commands):
            require_runnable(command)
            if "--dry-run" in command and command.startswith("mesh dm "):
                line = command.replace("<GATEWAY>", "deadbe0a")
                result = invoke(runner, shlex.split(line)[1:], env)
                assert result.exit_code == ExitCode.OK, (command, result.output)


@pytest.fixture
def page(runner: CliRunner, env: dict[str, str]) -> Callable[..., Page]:
    return lambda *options: Page(runner, env, *options)


Show = Callable[..., Page]
Fleet = Callable[..., Path]
Answer = Callable[..., None]


def test_without_any_file_it_names_init_and_offers_nothing(
    runner: CliRunner, env: dict[str, str], page: Show, tmp_path: Path
) -> None:
    env["MESHPROVISION_DB_PATH"] = str(tmp_path / "none" / "db.ods")
    env["MESHPROVISION_TEMPLATE_PATH"] = str(tmp_path / "none" / "template.yaml")

    shown = page()
    asked = invoke(runner, ["--interactive", "next"], env, input="y\n")

    assert (shown.code, shown.commands, shown.kinds) == (0, ["mesh init"], ["setup"])
    assert shown.document["partial"] is True
    assert "What else there is to do shows once that is done." in shown.text
    assert asked.stderr == shown.text  # no wizard: it writes nothing
    assert not (tmp_path / "none").exists()


def test_an_empty_database_leads_to_the_first_node(page: Show, seed_db: Fleet) -> None:
    seed_db()

    shown = page()

    assert shown.commands == ["mesh provision --dry-run"]
    assert "no active node yet" in shown.text
    assert "To refresh" not in shown.text


def test_nothing_to_do_is_said_with_what_is_known(page: Show, fleet: Fleet) -> None:
    fleet(second={"firmware_version": _NEW})

    shown = page()

    assert shown.items == []
    assert "\nNothing to do.\n" in shown.text
    assert "Stored: no answer of a node is stored; no health history; database" in shown.text


@pytest.mark.parametrize(
    ("which", "text", "command", "code"),
    [
        ("template", "lora: [", "mesh template validate", ExitCode.CONFIG),
        ("db", "no spreadsheet", "mesh db verify", ExitCode.DB),
        ("fleets", "fleets: [", "mesh template validate", ExitCode.CONFIG),
    ],
)
def test_a_file_that_does_not_load_comes_first_and_gives_its_exit_code(
    env: dict[str, str], page: Show, fleet: Fleet, which: str, text: str, command: str, code: int
) -> None:
    database = fleet()
    template = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    paths = {"template": template, "db": database, "fleets": template.parent / "fleets.yaml"}
    paths[which].write_text(text, encoding="utf-8")

    shown = page()

    assert shown.code == code
    assert shown.commands[0] == command
    assert "does not load: " in shown.items[0]["text"]
    assert shown.document["setup_loads"] is False
    assert (len(shown.items) > 1) == (which == "fleets")  # the nodes can still be looked at


def test_a_node_behind_leads_to_a_dry_run_of_the_transfer(page: Show, fleet: Fleet) -> None:
    fleet()

    shown = page()

    assert shown.commands == [f"mesh dm seed deadbe01 deadbe02 {_VIA}"]
    assert shown.items[0]["kind"] == "firmware"
    assert (shown.items[0]["node_id"], shown.items[0]["target_id"]) == ("deadbe01", "deadbe02")


def test_a_version_a_website_gave_after_the_last_answer_counts(
    page: Show, fleet: Fleet, answer: Answer, env: dict[str, str], cache: Path
) -> None:
    """The sender answered with an old version once, and loranet had a newer one since."""
    fleet(first={"last_updated_ts": _NOW - timedelta(days=9)})
    answer("deadbe01", 5, f"FW {_OLD} @b91ac37 rak4631-tiny-router", command=DmCommand.VER)
    seed = f"mesh dm seed deadbe01 deadbe02 {_VIA}"
    assert seed not in page().commands
    entry = Entry(
        EntryKind.RECORDED,
        _NOW,
        database_name(Path(env["MESHPROVISION_DB_PATH"])),
        "deadbe01",
        "Hilltop",
        "firmware_version",
        _OLD,
        _NEW,
        "loranet",
        Trust.AGGREGATOR,
        _NOW - timedelta(hours=1),
    )
    assert append_entries(cache, [entry])

    assert seed in page().commands


def test_a_sender_that_lists_the_receiver_is_preferred(
    page: Show, seed_db: Fleet, answer: Answer
) -> None:
    newer = {"firmware_version": _NEW}
    nodes = [
        _node("deadbe01", "EX01", **newer),
        _node("deadbe02", "EX02", firmware_version=_OLD),
        _node("deadbe03", "EX03", **newer),
        _node("deadbe0a", "GW0A", authorized_admin_keys=(), build_env="rak4631", **newer),
    ]
    seed_db(nodes=nodes, keys=_keys("deadbe01", "deadbe02", "deadbe03", "deadbe0a"))
    lists = "DIR 1/1 n=1\n!deadbe{} EX 14.3 4m"
    answer("deadbe01", 1, lists.format("03"), command=DmCommand.DIRECTS)
    better = page()
    answer("deadbe03", 1, lists.format("01"), command=DmCommand.DIRECTS)
    neither = page()

    assert better.commands == [f"mesh dm seed deadbe03 deadbe02 {_VIA}"]
    assert neither.commands == [f"mesh dm seed deadbe01 deadbe02 {_VIA}"]


def test_a_running_transfer_waits_until_it_is_time_to_ask(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet()
    _note(cache, 11)
    asked = page()
    answer("deadbe01", 10.5, _sends(4))
    answer("deadbe01", 0.5, _sends(104))
    waits = page()

    assert asked.commands == [f"mesh dm ask deadbe01 ota {_VIA}"]
    assert "no answer stored since tells of that transfer" in asked.text
    assert waits.commands == ["mesh dm progress deadbe01"]
    assert "sending 30 min ago, with 104 of 277 parts (37 %), about 17 h more" in waits.text
    assert "Ask again in about 2 h. Until then:" in waits.text


def test_a_stalled_transfer_is_due(page: Show, fleet: Fleet, cache: Path, answer: Answer) -> None:
    fleet()
    _note(cache, 11)
    answer("deadbe01", 5, _sends(44))
    answer("deadbe01", 2, _sends(44))

    shown = page()

    assert "it may have stalled. Ask again:" in shown.text
    assert shown.commands == [f"mesh dm ask deadbe01 ota {_VIA}"]


def test_a_busy_node_is_asked_whether_one_runs(page: Show, fleet: Fleet, cache: Path) -> None:
    fleet()
    _note(cache, 2, state="busy")

    shown = page()

    assert "was busy with another" in shown.text
    assert shown.commands == [f"mesh dm ask deadbe01 ota {_VIA}"]


def test_a_transfer_that_is_over_leads_to_the_receiver_or_to_another_try(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet()
    _note(cache, 9, finished_at=_ago(1), state="verified")
    received = page()
    _note(cache, 9, finished_at=_ago(1), state="failed")
    failed = page()
    answer("deadbe02", 0.5, f"OTA installed {_NEW} 277/277 seed")
    seen_to = page()

    assert received.commands == [f"mesh dm ask deadbe02 ota {_VIA}"]
    assert failed.commands == [f"mesh dm seed deadbe01 deadbe02 {_VIA}"]
    assert failed.kinds == ["transfer"]
    assert "transfer" not in seen_to.kinds


def test_unreadable_notes_start_nothing(page: Show, fleet: Fleet, cache: Path) -> None:
    fleet()
    path = cache / SEEDS_FILENAME
    path.parent.mkdir(mode=0o700)
    path.write_text("{", encoding="utf-8")

    assert page().commands == ["mesh dm seed-status"]


def test_a_ready_image_is_installed_only_by_a_new_answer(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet()
    answer("deadbe02", 5, _ready())
    old = page()
    answer("deadbe02", 0.5, _ready())
    fresh = page()
    answer("deadbe02", 0.1, _ready(100))
    partial = page()

    assert old.commands == [f"mesh dm ask deadbe02 ota {_VIA}"]
    assert f"held all of {_NEW} 5 h ago" in old.text
    assert fresh.commands == [f"mesh dm install deadbe02 {_VIA}"]
    assert "Installing it reboots the node" in fresh.text
    assert "install" not in partial.kinds


def test_an_install_nobody_saw_the_end_of_leads_to_ver(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet()
    answer("deadbe02", 0.5, _ready())
    assert write_installs(cache, (InstallNote("!deadbe02", _ago(0.1)),))
    recent = page()
    assert write_installs(cache, (InstallNote("!deadbe02", _ago(0.4)),))
    later = page()
    answer("deadbe02", 0.2, *_VER, command=DmCommand.VER)
    told = page()

    assert recent.commands == later.commands == [f"mesh dm ask deadbe02 ver {_VIA}"]
    assert "Give it a few minutes" in recent.text
    assert "Give it a few minutes" not in later.text
    assert "install" not in told.kinds


def _heard(cache: Path, *, heard: float, asked: float) -> None:
    node = NodeId.from_hex("deadbe02")
    history = NodeHistory(node, fetched_at=_ago(asked), last_heard=_ago(heard))
    store = HistoryStore(cache / HISTORY_DIRNAME, clock=_NOW.timestamp)
    store.update(node, lambda _: history)


def test_a_critical_node_is_looked_up_first_and_asked_then(
    page: Show, fleet: Fleet, cache: Path
) -> None:
    fleet(second={"watch": "critical", "firmware_version": _NEW})
    never = page()
    _heard(cache, heard=72, asked=48)
    stale = page()
    _heard(cache, heard=72, asked=0.5)
    late = page()
    _heard(cache, heard=0.5, asked=0.2)
    fine = page()

    assert never.commands == stale.commands == ["mesh health deadbe02"]
    assert "nothing stored says when it was last heard" in never.text
    assert "last heard 3 days ago, by what is stored" in stale.text
    assert late.commands == [f"mesh dm ask deadbe02 ver {_VIA}"]
    assert fine.items == []


def test_a_quiet_node_is_not_looked_after(page: Show, fleet: Fleet) -> None:
    fleet(second={"watch": "quiet", "firmware_version": _NEW})

    assert page().items == []


def test_without_a_contact_the_web_is_not_named_as_a_way(
    env: dict[str, str], page: Show, fleet: Fleet
) -> None:
    fleet(second={"watch": "critical", "firmware_version": _NEW})
    env["MESHPROVISION_CONTACT"] = "me@example.com"

    shown = page()

    assert shown.commands == [None, "mesh health deadbe02 --no-fetch"]
    assert "MESHPROVISION_CONTACT" in shown.items[0]["text"]


def test_an_answer_with_an_unknown_build_is_to_be_recorded(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet(second={"build_env": "", "firmware_version": _NEW})
    answer("deadbe02", 3, *_VER, command=DmCommand.VER)
    shown = page()
    fleet(second={"build_env": "", "last_updated_ts": _NOW - timedelta(hours=2)})
    newer_row = page()

    assert shown.commands == ["mesh dm record deadbe02"]
    assert "build_env" in shown.items[0]["text"]
    assert "mesh dm record" not in newer_row.text


def test_an_answer_older_than_the_database_is_not_called_the_newer_one(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    """Somebody typed a newer version by hand after the node answered."""
    fleet(second={"firmware_version": "2.8.9.2612290000", "build_env": "rak4631"})
    answer("deadbe02", 5, *_VER, command=DmCommand.VER)

    shown = page()

    assert shown.commands == ["mesh dm record deadbe02 --dry-run"]
    text = shown.items[0]["text"]
    assert "answered 5 h ago" in text
    assert "the database has the newer 2.8.9.2612290000" in text


@pytest.mark.parametrize(
    ("has_key", "command", "more", "said"),
    [
        (False, None, (), "nothing proves that deadbe02 sent it"),
        (True, None, (), None),
        (False, DmCommand.VER, (), None),
        (True, DmCommand.VER, ("BAT 87%",), "mesh cannot read all of it"),
    ],
)
def test_why_an_answer_was_not_recorded_is_said(
    page: Show,
    seed_db: Callable[..., Path],
    answer: Answer,
    has_key: bool,
    command: DmCommand | None,
    more: tuple[str, ...],
    said: str | None,
) -> None:
    second = _node("deadbe02", "EX02", build_env="", firmware_version=_OLD)
    seed_db(nodes=[second], keys=_keys("deadbe02") if has_key else [])
    answer("deadbe02", 3, *_VER, *more, command=command)

    [item] = [item for item in page().items if "mesh dm record" in (item["command"] or "")]

    is_plain = said is None
    assert item["command"] == "mesh dm record deadbe02" + ("" if is_plain else " --dry-run")
    for text in ("nothing proves that deadbe02 sent it", "mesh cannot read all of it"):
        assert (text in item["text"]) == (text == said)


def test_what_the_budget_refuses_now_is_not_named(
    page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    fleet()
    answer("deadbe02", 0.5, _ready())
    assert write_journal(cache, (AirtimeCharge(_ago(0.2), "!deadbe01", 36.0),))

    shown = page()

    assert shown.commands == ["mesh dm show deadbe02"]
    assert shown.items[0]["blocked_by"] == ["budget_spent"]
    assert "mesh would refuse that now (budget spent)" in shown.text


def test_nodes_in_no_fleet_are_named_only_where_that_helps(
    env: dict[str, str], page: Show, fleet: Fleet
) -> None:
    current = {"firmware_version": _NEW}
    fleet(second=current)
    ours = page()
    fleet(second={**current, "management": ManagementMode.OBSERVED})
    friend = page()
    fleets = Path(env["MESHPROVISION_TEMPLATE_PATH"]).parent / "fleets.yaml"
    fleets.write_text("fleets:\n  hilltops: {}\n  friends: {manage: false}\n", encoding="utf-8")
    both = page()

    assert ours.items == []
    assert friend.commands == ["mesh fleet set deadbe02 --watch quiet"]
    assert both.commands == [
        "mesh fleet set deadbe01 deadbe0a --fleet hilltops",
        "mesh fleet set deadbe02 --fleet <FLEET>",
    ]


def test_own_nodes_are_not_sent_to_a_fleet_mesh_does_not_manage(
    env: dict[str, str], page: Show, fleet: Fleet
) -> None:
    fleet(second={"firmware_version": _NEW})
    fleets = Path(env["MESHPROVISION_TEMPLATE_PATH"]).parent / "fleets.yaml"
    fleets.write_text("fleets:\n  friends: {manage: false}\n", encoding="utf-8")

    assert page().items == []


def test_an_image_the_node_runs_already_does_not_wait(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet(second={"firmware_version": _NEW})
    answer("deadbe02", 0.5, _ready())

    assert page().items == []


def test_a_failed_transfer_is_not_tried_again_while_another_runs(
    page: Show, fleet: Fleet, cache: Path
) -> None:
    fleet()
    over = SeedNote(
        "!deadbe01", "!deadbe02", _ago(9), _NEW, True, finished_at=_ago(1), state="failed"
    )
    runs = SeedNote("!deadbe0a", "!deadbe01", _ago(0.5), _NEW, True)
    assert write_seeds(cache, (over, runs))

    shown = page()

    assert [item["node_id"] for item in shown.items] == ["deadbe0a"]


def test_without_another_node_there_is_no_gateway_to_name(
    page: Show, seed_db: Fleet, answer: Answer
) -> None:
    seed_db(nodes=[_node("deadbe02", "EX02", firmware_version=_OLD)])
    answer("deadbe02", 0.5, _ready())

    [item] = [item for item in page().items if item["kind"] == "install"]

    assert item["command"] == "mesh dm show deadbe02"
    assert item["blocked_by"] == ["gateway_not_in_database"]


def test_an_admin_without_a_key_comes_last(env: dict[str, str], page: Show, fleet: Fleet) -> None:
    fleet()
    template = Path(env["MESHPROVISION_TEMPLATE_PATH"])
    text = template.read_text(encoding="utf-8")
    template.write_text(
        re.sub(r"^admin_nodes:.*$", "admin_nodes: [ADMIN1]", text, flags=re.MULTILINE),
        encoding="utf-8",
    )

    shown = page()

    assert shown.kinds == ["firmware", "admin_key"]
    assert shown.commands[-1] == "mesh admin bootstrap --ref ADMIN1 --dry-run"


def _aged(path: Path, days: float) -> Path:
    """Let a database be last changed so many days ago."""
    os.utime(path, (_ago(24 * days),) * 2)
    return path


def test_a_database_nothing_was_compared_with_for_long_is_the_last_item(
    page: Show, fleet: Fleet
) -> None:
    towns = {"fleet": "town"}
    _aged(fleet(first=towns, second=towns), 15)

    shown = page()

    assert shown.kinds == ["firmware", "database"]
    assert shown.commands[-1] == "mesh db scan"
    assert "For 15 days mesh noted no news of your nodes" in shown.text
    assert shown.document["stored"]["compared_at"] == "2026-12-14T14:00:00+00:00"
    assert "database" not in page("--fleet", "town").kinds


def test_no_scan_is_named_where_mesh_may_note_nothing(
    page: Show, fleet: Fleet, env: dict[str, str]
) -> None:
    """It would be named again right after it was run."""
    _aged(fleet(second={"firmware_version": _NEW}), 40)
    assert page().kinds == ["database"]
    env["MESHPROVISION_NO_AUTO_RECORD"] = "1"

    assert page().kinds == []


def test_after_fourteen_days_and_not_before(page: Show, fleet: Fleet) -> None:
    path = fleet(second={"firmware_version": _NEW})

    _aged(path, 14)
    assert page().kinds == []
    _aged(path, 14 + 1 / 24)
    assert page().kinds == ["database"]


@pytest.mark.parametrize("source", ["look", "answer", "row", "journal", "health"])
def test_news_of_any_source_counts_as_a_comparison(
    source: str, page: Show, fleet: Fleet, cache: Path, answer: Answer
) -> None:
    day_ago = _NOW - timedelta(days=1)
    row = {"last_updated_ts": day_ago} if source == "row" else {}
    path = _aged(fleet(first=row, second={"firmware_version": _NEW}), 30)
    name = database_name(path)
    if source == "look":
        assert note_look(cache, name, day_ago)
    if source == "answer":
        answer("deadbe01", 24, *_VER, command=DmCommand.VER)
    if source == "health":
        _heard(cache, heard=24, asked=24)
    if source == "journal":
        entry = Entry(
            at=day_ago,
            database=name,
            node="deadbe01",
            name="Hilltop",
            column="role",
            before="",
            after="CLIENT",
            source="gateway deadbe0a",
            observed_at=day_ago,
            kind=EntryKind.DIFFERS,
            trust=Trust.HEARD,
        )
        append_entries(cache, [entry])

    shown = page()

    assert "database" not in shown.kinds
    assert shown.document["stored"]["compared_at"] == "2026-12-28T14:00:00+00:00"


def test_another_databases_comparison_does_not_count(page: Show, fleet: Fleet, cache: Path) -> None:
    _aged(fleet(second={"firmware_version": _NEW}), 30)
    note_look(cache, "/other.ods", _NOW)

    assert page().kinds == ["database"]


def test_one_fleet_only(page: Show, fleet: Fleet, cache: Path) -> None:
    fleet(first={"fleet": "hilltops"}, second={"fleet": "town", "watch": "critical"})

    town, hills = page("--fleet", "town"), page("--fleet", "hilltops")

    assert town.kinds == ["critical", "firmware"]
    assert "for fleet town" in town.text
    assert hills.items == []
    assert "Nothing to do for fleet hilltops." in hills.text


def test_an_unknown_fleet_is_an_error(runner: CliRunner, env: dict[str, str], fleet: Fleet) -> None:
    fleet()

    assert invoke(runner, ["next", "--fleet", "nowhere"], env).exit_code == ExitCode.CONFIG


def test_critical_nodes_nobody_looked_up_are_one_item(page: Show, seed_db: Fleet) -> None:
    nodes = [_node(f"deadbe{n:02x}", f"E{n}", watch="critical") for n in range(1, 11)]
    seed_db(nodes=nodes, keys=[])

    [item] = [item for item in page().items if item["kind"] == "critical"]

    assert item["command"] == "mesh health " + " ".join(f"deadbe{n:02x}" for n in range(1, 11))
    assert item["node_id"] is None
    assert item["text"].startswith("deadbe01, deadbe02, deadbe03, deadbe04, deadbe05 and 5 more")


def test_the_list_is_cut_after_seven_and_the_document_is_not(
    page: Show, seed_db: Fleet, answer: Answer
) -> None:
    nodes = [_node(f"deadbe{n:02x}", f"E{n}", firmware_version=_OLD) for n in range(1, 10)]
    seed_db(nodes=nodes)
    for node in nodes:
        answer(node.node_id, 5, _ready())

    short, long = page(), page("--all")

    assert "\n7. " in short.text
    assert "\n8. " not in short.text
    assert f"and {len(short.items) - 7} more (`mesh next --all`)" in short.text
    assert f"\n{len(long.items)}. " in long.text
    assert "mesh next --all" not in long.text
    assert len(short.items) == len(long.items) > 7


def test_the_whole_text_and_the_shape_of_the_document(
    page: Show, fleet: Fleet, answer: Answer
) -> None:
    fleet()
    answer("deadbe02", 0.5, _ready())

    shown = page()

    text = re.sub(r"database changed .* ago", "database changed X ago", shown.text)
    assert text == (
        "What to do now, by what is stored here; no node was asked.\n"
        "  Stored: newest answer of a node 30 min ago (deadbe02); no health history; database "
        "changed X ago.\n"
        "  To refresh that: `mesh health` (from the web), or `mesh dm ask NODE ota --gateway GW "
        "--transmit` (over the radio).\n"
        f"1. deadbe02 holds all of {_NEW}. Installing it reboots the node. See first whether "
        "that is allowed:\n"
        "      mesh dm install EX02 --gateway GW0A --dry-run\n"
    )
    document = shown.document
    assert list(document) == ["generated_at", "stored", "setup_loads", "partial", "items"]
    assert document["generated_at"] == "2026-12-29T14:00:00+00:00"
    assert document["stored"].keys() == {
        "answer_at",
        "answer_node_id",
        "health_at",
        "database_at",
        "compared_at",
    }
    assert document["stored"]["answer_at"] == "2026-12-29T13:30:00+00:00"
    [item] = document["items"]
    assert list(item) == ["kind", "node_id", "target_id", "text", "command", "blocked_by"]


def test_the_commands_carry_the_file_options_of_the_run(
    runner: CliRunner, env: dict[str, str], fleet: Fleet
) -> None:
    database = str(fleet())

    result = invoke(runner, ["--db-path", database, "next"], env)

    line = f"mesh --db-path {database} dm seed EX01 EX02 --gateway GW0A --dry-run"
    assert f"      {line}\n" in result.stderr
